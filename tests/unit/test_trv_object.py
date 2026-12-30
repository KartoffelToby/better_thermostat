"""Tests for the Trv domain object."""

from homeassistant.components.climate.const import HVACAction
import pytest

from custom_components.better_thermostat.model_fixes import (
    TRVZB,
    ZWA021,
    default as default_quirk,
)
from custom_components.better_thermostat.trv import (
    ECHO_SETPOINTS_LIMIT,
    PendingSetpoint,
    Trv,
)
from tests.factories import trv_record


def _make() -> Trv:
    return trv_record(entity_id="climate.trv", model="TRVZB")


class TestTypedAccess:
    """Typed attribute access is the primary interface."""

    def test_construction_defaults(self):
        """A fresh Trv carries the documented defaults."""
        trv = _make()
        assert trv.entity_id == "climate.trv"
        assert trv.valve_max_opening == 100.0
        assert trv.min_local_calibration == -7
        assert trv.calibration_received is True
        assert trv.ignore_trv_states is False
        assert trv.current_temperature is None
        assert trv.last_calibration == 0.0
        assert trv.max_temp == 30.0
        assert trv.last_calibration_requested is None
        assert trv.advanced == {}
        assert trv.extra == {}

    @pytest.mark.parametrize("ignoring", [True, False])
    def test_attribute_writes(self, ignoring):
        """Fields are plain mutable attributes."""
        trv = _make()
        trv.current_temperature = 21.5
        trv.ignore_trv_states = ignoring
        trv.hvac_action = HVACAction.HEATING
        assert trv.current_temperature == 21.5
        assert trv.ignore_trv_states is ignoring
        assert trv.hvac_action == HVACAction.HEATING


class TestExtraScratchpad:
    """Quirk-private bookkeeping lives in the ``extra`` dict."""

    def test_extra_starts_empty(self):
        """A fresh Trv has no scratchpad entries."""
        assert _make().extra == {}

    def test_extra_holds_quirk_keys(self):
        """Quirk keys are plain dict entries on ``extra``."""
        trv = _make()
        trv.extra["_trvzb_valve_bump_seq"] = 7
        assert trv.extra.get("_trvzb_valve_bump_seq") == 7

    def test_the_requested_calibration_is_a_typed_field(self):
        """The pre-clamp offset intent is a typed field, not a scratch key."""
        trv = trv_record(
            entity_id="climate.trv",
            last_calibration=-3.0,
            last_calibration_requested=-5.0,
        )
        assert trv.last_calibration == -3.0
        assert trv.last_calibration_requested == -5.0
        assert trv.extra == {}

    def test_no_dict_protocol(self):
        """Trv does not speak the dict protocol: attribute access only."""
        trv = _make()
        assert not hasattr(type(trv), "__getitem__")
        assert not hasattr(trv, "get")

    def test_truthiness(self):
        """A Trv instance is truthy (callers use ``entry or default``)."""
        assert bool(_make()) is True


class TestEchoSetpoints:
    """The setpoints a report may carry as BT's own write."""

    def test_a_fresh_trv_expects_no_echo(self):
        """Nothing has been written or confirmed, so nothing can echo."""
        trv = _make()
        assert trv.echo_setpoint_values() == []
        assert trv.confirmed_setpoint is None
        assert trv.last_setpoint_write_id == 0

    def test_each_trv_keeps_its_own_list(self):
        """A write remembered on one TRV is unknown to another."""
        first = _make()
        first.remember_setpoint_written(26.0)
        assert _make().echo_setpoint_values() == []

    def test_a_written_setpoint_is_remembered(self):
        """A write joins the values the device may echo."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        assert trv.echo_setpoint_values() == [26.0]

    def test_remembering_no_setpoint_adds_nothing(self):
        """A TRV with no setpoint on record has nothing to remember."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        trv.remember_setpoint_written(None)
        assert trv.echo_setpoint_values() == [26.0]

    def test_remembering_no_setpoint_does_not_spend_an_id(self):
        """An id stands for a command on the wire; nothing went out here."""
        trv = _make()
        written = trv.remember_setpoint_written(26.0)
        assert trv.remember_setpoint_written(None) == written

    def test_each_write_takes_the_next_id(self):
        """The id says when the command went out, so it only ever rises."""
        trv = _make()
        assert trv.remember_setpoint_written(26.0) == 1
        assert trv.remember_setpoint_written(25.0) == 2
        assert trv.remember_setpoint_written(26.0) == 3

    def test_a_repeated_write_is_remembered_once(self):
        """Writing a value that is already remembered adds no entry."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        trv.remember_setpoint_written(25.0)
        trv.remember_setpoint_written(26.0)
        assert sorted(trv.echo_setpoint_values()) == [25.0, 26.0]

    def test_a_repeated_write_becomes_the_newest_again(self):
        """The command last on the wire is the last one the bound gives up."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        trv.remember_setpoint_written(25.0)
        trv.remember_setpoint_written(26.0)
        assert trv.echo_setpoint_values() == [25.0, 26.0]

    def test_a_repeated_write_outlives_an_older_one_under_the_bound(self):
        """Re-sending 21.0 makes 22.0 the oldest, so 22.0 goes first."""
        trv = _make()
        for value in (21.0, 22.0, 23.0, 24.0, 25.0, 26.0, 27.0, 28.0):
            trv.remember_setpoint_written(value)
        trv.remember_setpoint_written(21.0)
        trv.remember_setpoint_written(29.0)
        assert 21.0 in trv.echo_setpoint_values()
        assert 22.0 not in trv.echo_setpoint_values()

    def test_the_bound_drops_the_oldest_write(self):
        """The bound counts the writes since the confirmation, oldest first."""
        trv = _make()
        trv.remember_setpoint_confirmed(20.0)
        for value in (21.0, 22.0, 23.0, 24.0, 25.0, 26.0, 27.0, 28.0, 29.0):
            trv.remember_setpoint_written(value)
        assert len(trv.echo_setpoint_values()) == ECHO_SETPOINTS_LIMIT
        assert trv.echo_setpoint_values() == [
            22.0,
            23.0,
            24.0,
            25.0,
            26.0,
            27.0,
            28.0,
            29.0,
        ]

    def test_the_confirmed_setpoint_outlives_the_bound(self):
        """The bound counts the writes alone, so the confirmed setpoint outlives it."""
        trv = _make()
        trv.remember_setpoint_confirmed(20.0)
        for value in (21.0, 22.0, 23.0, 24.0, 25.0, 26.0, 27.0, 28.0, 29.0):
            trv.remember_setpoint_written(value)
        assert trv.confirmed_setpoint == 20.0

    def test_an_unconfirmed_write_does_not_pin_the_oldest_value(self):
        """With no confirmation yet, the first write is evicted like any other."""
        trv = _make()
        for value in (21.0, 22.0, 23.0, 24.0, 25.0, 26.0, 27.0, 28.0, 29.0):
            trv.remember_setpoint_written(value)
        assert 21.0 not in trv.echo_setpoint_values()
        assert trv.echo_setpoint_values()[-1] == 29.0

    def test_a_confirmation_retires_the_writes_it_covers(self):
        """The awaited command and the writes before it cannot come back."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        awaited = trv.remember_setpoint_written(25.0)
        trv.remember_setpoint_confirmed(25.0, awaited)
        assert trv.confirmed_setpoint == 25.0
        assert trv.echo_setpoint_values() == []

    def test_a_confirmation_older_than_one_already_recorded_is_dropped(self):
        """Handing a shared device over lets two watchdogs answer out of order.

        The heating channel's watchdog is released without being stopped, so
        a second one can start and confirm first. The older answer must not
        put its command back as the one the device holds.
        """
        trv = _make()
        older = trv.remember_setpoint_written(23.0)
        newer = trv.remember_setpoint_written(25.0)
        trv.remember_setpoint_confirmed(25.0, newer)
        trv.remember_setpoint_confirmed(23.0, older)
        assert trv.confirmed_setpoint == 25.0

    def test_a_confirmation_at_the_recorded_id_still_applies(self):
        """Only an older answer is dropped; the same watchdog may answer once."""
        trv = _make()
        awaited = trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_confirmed(23.0, awaited)
        assert trv.confirmed_setpoint == 23.0
        assert trv.confirmed_write_id == awaited

    def test_a_confirmation_keeps_the_writes_issued_after_the_command(self):
        """Only one write is watched, so 24.0 and 25.0 are still in flight."""
        trv = _make()
        awaited = trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_written(24.0)
        trv.remember_setpoint_written(25.0)
        trv.remember_setpoint_confirmed(23.0, awaited)
        assert trv.confirmed_setpoint == 23.0
        assert trv.echo_setpoint_values() == [24.0, 25.0]

    def test_a_command_sent_again_does_not_retire_the_writes_between(self):
        """Confirming the first 23.0 must not take 24.0 with it.

        The device may be reporting either 23.0, and 24.0 went out after the
        one that was awaited, so it can still come back.
        """
        trv = _make()
        awaited = trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_written(24.0)
        trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_confirmed(23.0, awaited)
        assert trv.confirmed_setpoint == 23.0
        assert trv.echo_setpoint_values() == [24.0, 23.0]

    def test_a_confirmation_without_a_write_id_retires_nothing(self):
        """A caller that confirms without waiting has no boundary to retire against."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        trv.remember_setpoint_confirmed(26.0)
        assert trv.confirmed_setpoint == 26.0
        assert trv.echo_setpoint_values() == [26.0]

    def test_a_confirmation_without_a_command_retires_nothing(self):
        """A report with no setpoint confirms nothing, so nothing retires."""
        trv = _make()
        trv.remember_setpoint_written(26.0)
        trv.remember_setpoint_confirmed(None)
        assert trv.confirmed_setpoint is None
        assert trv.echo_setpoint_values() == [26.0]

    def test_an_adopted_turn_takes_the_place_of_the_confirmed_command(self):
        """After a turn to 22.0, the 20.5 BT confirmed earlier is no longer held."""
        trv = _make()
        awaited = trv.remember_setpoint_written(20.5)
        trv.commanded_setpoint = 20.5
        trv.remember_setpoint_confirmed(20.5, awaited)
        trv.remember_setpoint_adopted(22.0)
        assert trv.confirmed_setpoint == 22.0
        assert trv.commanded_setpoint == 22.0
        assert 20.5 not in trv.echo_setpoint_values()

    def test_an_adopted_turn_keeps_the_writes_in_flight(self):
        """23.0 went out unanswered, so it may still land after the turn."""
        trv = _make()
        trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_adopted(22.0)
        assert trv.echo_setpoint_values() == [23.0]

    def test_a_held_setpoint_becomes_one_bt_wrote(self):
        """20.0 turned at the device and wanted by the room is BT's own now."""
        trv = _make()
        awaited = trv.remember_setpoint_written(22.0)
        trv.commanded_setpoint = 22.0
        trv.remember_setpoint_confirmed(22.0, awaited)
        trv.remember_setpoint_held(20.0)
        assert (trv.commanded_setpoint, trv.confirmed_setpoint) == (20.0, 20.0)

    def test_a_held_setpoint_keeps_the_writes_in_flight(self):
        """23.0 went out unanswered, so it may still land after the match."""
        trv = _make()
        trv.remember_setpoint_written(23.0)
        trv.remember_setpoint_held(20.0)
        assert trv.echo_setpoint_values() == [23.0]

    def test_the_writes_are_a_typed_field_with_its_own_default(self):
        """The list is a typed field like the rest, with its own default."""
        seeded = trv_record(
            entity_id="climate.trv", pending_setpoints=[PendingSetpoint(26.0, 1)]
        )
        bare = trv_record(entity_id="climate.trv")
        assert seeded.echo_setpoint_values() == [26.0]
        assert bare.echo_setpoint_values() == []

    def test_remember_setpoint_echo_without_active_watchdog_survives_zero_retire_and_retires_on_later_write(
        self,
    ):
        """An unconfirmed echo survives stale confirmations and retires on a later write."""
        trv = trv_record(
            entity_id="climate.trv",
            confirmed_setpoint=21.0,
            confirmed_write_id=2,
            last_setpoint_write_id=2,
        )
        trv.remember_setpoint_echo(30.0)
        assert trv.echo_setpoint_values() == [30.0]
        assert trv.last_setpoint_write_id == 2
        assert trv.last_setpoint_echo_id == 3

        trv.remember_setpoint_confirmed(21.0, trv.confirmed_write_id)
        assert trv.echo_setpoint_values() == [30.0]

        later_id = trv.remember_setpoint_written(21.0)
        assert later_id == 4
        assert trv.last_setpoint_write_id == 4
        trv.remember_setpoint_confirmed(21.0, later_id)
        assert trv.echo_setpoint_values() == []

    def test_remember_setpoint_echo_survives_active_watchdog_confirmation(self):
        """An echo recorded while a watchdog is active survives its confirmation."""
        trv = trv_record(
            entity_id="climate.trv", confirmed_write_id=1, last_setpoint_write_id=1
        )
        active_id = trv.remember_setpoint_written(21.0)
        assert active_id == 2
        assert trv.last_setpoint_write_id == 2

        trv.remember_setpoint_echo(30.0)
        assert trv.last_setpoint_write_id == active_id
        assert trv.echo_setpoint_values() == [21.0, 30.0]

        trv.remember_setpoint_confirmed(21.0, active_id)
        assert trv.confirmed_setpoint == 21.0
        assert trv.echo_setpoint_values() == [30.0]

        later_id = trv.remember_setpoint_written(22.0)
        assert later_id > active_id
        assert trv.last_setpoint_write_id == later_id
        trv.remember_setpoint_confirmed(22.0, later_id)
        assert trv.echo_setpoint_values() == []


class TestSupersededSetpoints:
    """The setpoints a confirmation replaced, which a device may still report."""

    def test_a_confirmation_keeps_what_it_replaced_until_the_deadline(self):
        """The setpoint held before and the retired writes stay until the deadline."""
        trv = _make()
        trv.remember_setpoint_confirmed(5.0, trv.remember_setpoint_written(5.0))
        trv.remember_setpoint_written(18.0)
        awaited = trv.remember_setpoint_written(20.0)
        trv.remember_setpoint_confirmed(20.0, awaited, superseded_until=130.0)

        assert trv.echo_setpoint_values() == []
        assert trv.superseded_setpoint_values(100.0) == [5.0, 18.0]
        assert trv.superseded_setpoint_values(130.0) == []

    def test_a_confirmation_without_a_deadline_keeps_nothing(self):
        """Confirming what the device holds in place of a write replaces no report."""
        trv = _make()
        trv.remember_setpoint_confirmed(5.0, trv.remember_setpoint_written(5.0))
        trv.remember_setpoint_confirmed(20.0, trv.remember_setpoint_written(20.0))

        assert trv.superseded_setpoint_values(0.0) == []

    def test_the_confirmed_value_is_not_superseded(self):
        """A write of the value the device already held replaces nothing."""
        trv = _make()
        trv.remember_setpoint_confirmed(20.0, trv.remember_setpoint_written(20.0))
        awaited = trv.remember_setpoint_written(20.0)
        trv.remember_setpoint_confirmed(20.0, awaited, superseded_until=130.0)

        assert trv.superseded_setpoint_values(100.0) == []

    def test_writes_still_on_the_wire_are_not_superseded(self):
        """A write made while the wait ran stays pending, not superseded."""
        trv = _make()
        awaited = trv.remember_setpoint_written(20.0)
        trv.remember_setpoint_written(21.0)
        trv.remember_setpoint_confirmed(20.0, awaited, superseded_until=130.0)

        assert trv.echo_setpoint_values() == [21.0]
        assert trv.superseded_setpoint_values(100.0) == []

    def test_a_later_confirmation_renews_a_value_it_replaces_again(self):
        """A value replaced a second time carries the later deadline."""
        trv = _make()
        trv.remember_setpoint_confirmed(5.0, trv.remember_setpoint_written(5.0))
        trv.remember_setpoint_confirmed(
            20.0, trv.remember_setpoint_written(20.0), superseded_until=130.0
        )
        trv.remember_setpoint_confirmed(
            5.0, trv.remember_setpoint_written(5.0), superseded_until=150.0
        )
        trv.remember_setpoint_confirmed(
            20.0, trv.remember_setpoint_written(20.0), superseded_until=170.0
        )

        assert trv.superseded_setpoint_values(140.0) == [20.0, 5.0]
        assert trv.superseded_setpoint_values(160.0) == [5.0]
        assert trv.superseded_setpoint_values(170.0) == []

    def test_an_adopted_turn_drops_the_superseded_values(self):
        """After a press the device no longer repeats what it held before."""
        trv = _make()
        trv.remember_setpoint_confirmed(20.5, trv.remember_setpoint_written(20.5))
        trv.remember_setpoint_confirmed(
            24.5, trv.remember_setpoint_written(24.5), superseded_until=100.0
        )
        trv.remember_setpoint_adopted(17.0)
        trv.remember_setpoint_confirmed(
            17.0, trv.remember_setpoint_written(17.0), superseded_until=110.0
        )

        assert trv.superseded_setpoint_values(50.0) == []

    def test_a_superseded_value_away_from_the_command_is_held_in_its_place(self):
        """Only a superseded value a window or more from the command is held."""
        trv = _make()
        trv.remember_setpoint_confirmed(5.0, trv.remember_setpoint_written(5.0))
        trv.remember_setpoint_confirmed(
            20.0, trv.remember_setpoint_written(20.0), superseded_until=130.0
        )
        trv.commanded_setpoint = 20.0

        assert trv.holds_superseded_setpoint(5.0, 0.49, 100.0)
        assert not trv.holds_superseded_setpoint(5.0, 0.49, 130.0)
        assert not trv.holds_superseded_setpoint(20.0, 0.49, 100.0)
        assert not trv.holds_superseded_setpoint(12.0, 0.49, 100.0)

    def test_the_bound_drops_the_oldest_superseded_value(self):
        """No more superseded values are kept than unconfirmed writes."""
        trv = _make()
        for value in range(ECHO_SETPOINTS_LIMIT + 2):
            trv.remember_setpoint_confirmed(
                float(value),
                trv.remember_setpoint_written(float(value)),
                superseded_until=100.0,
            )

        kept = trv.superseded_setpoint_values(0.0)
        assert len(kept) == ECHO_SETPOINTS_LIMIT
        assert 0.0 not in kept


class TestTrvCapabilities:
    """Capabilities derive from the discovered device surface."""

    def test_bare_trv_has_no_write_capabilities(self):
        """Without entities or quirks nothing is writable."""
        caps = _make().capabilities()
        assert caps.supports_offset_write is False
        assert caps.supports_valve_write is False

    def test_offset_capability_follows_the_calibration_entity(self):
        """A local calibration entity enables offset writes."""
        trv = _make()
        trv.local_temperature_calibration_entity = "number.cal"
        assert trv.capabilities().supports_offset_write is True

    def test_valve_capability_from_writable_entity(self):
        """A writable valve position entity enables valve writes."""
        trv = _make()
        trv.valve_position_entity = "number.valve"
        trv.valve_position_writable = True
        assert trv.capabilities().supports_valve_write is True

    def test_readonly_valve_entity_is_not_enough(self):
        """A read-only valve entity does not enable valve writes."""
        trv = _make()
        trv.valve_position_entity = "number.valve"
        trv.valve_position_writable = False
        assert trv.capabilities().supports_valve_write is False

    def test_unknown_hvac_modes_disable_off(self):
        """A TRV that never reported its modes is conservatively no-off.

        BT then sends min temperature instead of an OFF the device may not
        support.
        """
        trv = _make()
        assert trv.hvac_modes is None
        assert trv.capabilities().supports_off_mode is False

    def test_off_in_hvac_modes_enables_off(self):
        """A reported mode list containing off keeps the OFF capability."""
        trv = _make()
        trv.hvac_modes = ["heat", "off"]
        assert trv.capabilities().supports_off_mode is True

    def test_hvac_modes_without_off_disable_off(self):
        """A reported mode list without off yields no OFF capability."""
        trv = _make()
        trv.hvac_modes = ["heat", "auto"]
        assert trv.capabilities().supports_off_mode is False

    def test_off_offered_in_the_device_spelling_enables_off(self):
        """A list naming its modes ``HVACMode.OFF`` still offers OFF.

        The cached list holds the device's own spelling, so the capability
        is decided on the normalized list.
        """
        trv = _make()
        trv.hvac_modes = ["HVACMode.HEAT", "HVACMode.OFF"]
        assert trv.capabilities().supports_off_mode is True

    def test_no_off_in_the_device_spelling_disables_off(self):
        """A device genuinely without OFF still yields no OFF capability."""
        trv = _make()
        trv.hvac_modes = ["HVACMode.HEAT", "HVACMode.AUTO"]
        assert trv.capabilities().supports_off_mode is False

    def test_no_off_system_mode_config_disables_off(self):
        """The explicit no_off_system_mode config wins over the mode list."""
        trv = _make()
        trv.hvac_modes = ["heat", "off"]
        trv.advanced = {"no_off_system_mode": True}
        assert trv.capabilities().supports_off_mode is False

    @pytest.mark.parametrize("stored", ["true", "True", 1])
    def test_a_stored_true_spelling_disables_off(self, stored):
        """An older entry's ``"true"`` reads as the options flow saves it."""
        trv = _make()
        trv.hvac_modes = ["heat", "off"]
        trv.advanced = {"no_off_system_mode": stored}
        assert trv.capabilities().supports_off_mode is False

    @pytest.mark.parametrize("stored", ["false", 0, None])
    def test_a_stored_false_spelling_keeps_off(self, stored):
        """A false spelling leaves the mode list to decide."""
        trv = _make()
        trv.hvac_modes = ["heat", "off"]
        trv.advanced = {"no_off_system_mode": stored}
        assert trv.capabilities().supports_off_mode is True

    def test_valve_capability_from_quirk_override(self):
        """A quirk-provided override_set_valve enables valve writes."""

        class _Quirk(default_quirk._Surface):
            @staticmethod
            async def override_set_valve(bt, entity_id, percent):
                return True

        trv = _make()
        trv.model_quirks = _Quirk()
        assert trv.capabilities().supports_valve_write is True

    def test_the_default_quirks_claim_no_valve_support(self):
        """A model without a quirk file of its own gets the default module.

        Every device whose model has no ``model_fixes/<model>.py`` loads
        this module, so a valve override living in it would report valve
        support for the entire long tail of TRVs.
        """
        trv = _make()
        trv.model_quirks = default_quirk
        trv.valve_position_entity = None
        assert trv.capabilities().supports_valve_write is False

    @pytest.mark.parametrize("quirks", [TRVZB, ZWA021], ids=["TRVZB", "ZWA021"])
    def test_a_model_that_drives_its_valve_keeps_the_capability(self, quirks):
        """The modules that do command a valve still report one."""
        trv = _make()
        trv.model_quirks = quirks
        assert trv.capabilities().supports_valve_write is True
