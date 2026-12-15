"""Whether each TRV takes what Better Thermostat writes, and if not, why."""

from dataclasses import replace
from datetime import UTC, datetime
import itertools
from unittest.mock import MagicMock

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.adapters.delegate import WriteOutage
from custom_components.better_thermostat.core.trv_status import (
    TrvConditions,
    TrvStatus,
    room_trv_status,
    trv_status,
)
from custom_components.better_thermostat.sensor import BetterThermostatTrvStatusSensor
from custom_components.better_thermostat.trv import BudgetRetry, WithdrawnHvacMode
from custom_components.better_thermostat.utils import trv_status as trv_status_module
from custom_components.better_thermostat.utils.controlling import (
    _offset_entity_reports_an_offset,
)
from custom_components.better_thermostat.utils.trv_status import (
    room_trv_statuses,
    trv_status_details,
)
from tests.factories import ThermostatStandIn, make_trv

_EVERY_CONDITION = TrvConditions(
    unavailable=True,
    initializing=True,
    failing_writes=("setpoint",),
    setpoint_not_applied=True,
    refused_valve_writes=2,
    offset_at_limit=True,
)

_ROOM_SEVERITY = (
    TrvStatus.OFFLINE,
    TrvStatus.WRITE_FAILING,
    TrvStatus.SETPOINT_NOT_APPLIED,
    TrvStatus.VALVE_REFUSED,
    TrvStatus.OFFSET_AT_LIMIT,
    TrvStatus.INITIALIZING,
    TrvStatus.RELEASED,
    TrvStatus.OK,
)


class TestTrvStatus:
    def test_a_trv_without_a_condition_is_ok(self):
        assert trv_status(TrvConditions()) is TrvStatus.OK

    def test_a_released_trv_is_released_whatever_else_holds(self):
        conditions = replace(_EVERY_CONDITION, released=True)
        assert trv_status(conditions) is TrvStatus.RELEASED

    def test_each_condition_outranks_the_ones_below_it(self):
        """Lifting the most severe condition reveals the next one."""
        c0 = _EVERY_CONDITION
        assert trv_status(c0) is TrvStatus.OFFLINE
        c1 = replace(c0, unavailable=False)
        assert trv_status(c1) is TrvStatus.WRITE_FAILING
        c2 = replace(c1, failing_writes=())
        assert trv_status(c2) is TrvStatus.SETPOINT_NOT_APPLIED
        c4 = replace(c2, setpoint_not_applied=False)
        assert trv_status(c4) is TrvStatus.VALVE_REFUSED
        c5 = replace(c4, refused_valve_writes=0)
        assert trv_status(c5) is TrvStatus.OFFSET_AT_LIMIT
        c6 = replace(c5, offset_at_limit=False)
        assert trv_status(c6) is TrvStatus.INITIALIZING
        c7 = replace(c6, initializing=False)
        assert trv_status(c7) is TrvStatus.OK

    def test_the_room_shows_its_most_severe_trv(self):
        statuses = [TrvStatus.OK, TrvStatus.RELEASED, TrvStatus.VALVE_REFUSED]
        assert room_trv_status(statuses) is TrvStatus.VALVE_REFUSED

    @pytest.mark.parametrize(
        ("more_severe", "less_severe"), list(itertools.pairwise(_ROOM_SEVERITY))
    )
    def test_the_room_ranks_each_state_above_the_next(self, more_severe, less_severe):
        assert room_trv_status([less_severe, more_severe]) is more_severe
        assert room_trv_status([more_severe, less_severe]) is more_severe

    def test_a_room_without_trvs_is_ok(self):
        assert room_trv_status([]) is TrvStatus.OK


@pytest.fixture(autouse=True)
def _available(monkeypatch):
    """Every TRV is available unless a test names it in ``_UNAVAILABLE``."""
    _UNAVAILABLE.clear()
    monkeypatch.setattr(
        trv_status_module,
        "is_trv_available",
        lambda _bt, entity_id: entity_id not in _UNAVAILABLE,
    )


_UNAVAILABLE: set[str] = set()


def _thermostat(*trvs):
    return ThermostatStandIn(
        real_trvs={trv.entity_id: trv for trv in trvs},
        released_trvs=set(),
        devices_released=False,
    )


class TestReadingTheThermostat:
    def test_a_trv_that_is_fine_publishes_its_state_alone(self):
        trv = make_trv("climate.a")
        assert trv_status_details(_thermostat(trv), "climate.a", trv) == {
            "status": "ok"
        }

    def test_failing_writes_name_their_channels_and_the_earliest_outage(self):
        trv = make_trv("climate.a")
        trv.unreachable_write_channels = {
            "valve adapter": WriteOutage(
                since=datetime(2026, 12, 7, 9, tzinfo=UTC), reported_at=0
            ),
            "temperature": WriteOutage(
                since=datetime(2026, 12, 7, 8, tzinfo=UTC), reported_at=0
            ),
        }
        details = trv_status_details(_thermostat(trv), "climate.a", trv)
        assert details == {
            "status": "write_failing",
            "failing_writes": ["temperature", "valve adapter"],
            "failing_since": "2026-12-07T08:00:00+00:00",
        }

    def test_refused_valve_writes_are_counted(self):
        trv = make_trv("climate.a")
        trv.refused_valve_writes = 3
        details = trv_status_details(_thermostat(trv), "climate.a", trv)
        assert details == {"status": "valve_refused", "refused_valve_writes": 3}

    def test_a_withdrawn_mode_command_is_no_refusal(self):
        """A mode command the room took back before the TRV confirmed it."""
        trv = make_trv("climate.a")
        trv.withdrawn_hvac_mode = WithdrawnHvacMode(mode="off", until=0.0)
        details = trv_status_details(_thermostat(trv), "climate.a", trv)
        assert details == {"status": "ok"}

    def test_each_condition_is_read_from_the_thermostat(self):
        released = make_trv("climate.released")
        missing = make_trv("climate.missing")
        late = make_trv("climate.late")
        late.awaiting_initialization = True
        stuck = make_trv("climate.stuck")
        stuck.setpoint_unapplied_reported = True
        limited = make_trv("climate.limited")
        limited.calibration_offset_at_limit_reported = True
        waiting = make_trv("climate.waiting")
        waiting.budget_retry = BudgetRetry(due_at=1.0, task=MagicMock())
        bt = _thermostat(released, missing, late, stuck, limited, waiting)
        bt.released_trvs = {"climate.released"}
        _UNAVAILABLE.add("climate.missing")

        room, details = room_trv_statuses(bt)

        assert room is TrvStatus.OFFLINE
        assert {entity_id: entry["status"] for entity_id, entry in details.items()} == {
            "climate.released": "released",
            "climate.missing": "offline",
            "climate.late": "initializing",
            "climate.stuck": "setpoint_not_applied",
            "climate.limited": "offset_at_limit",
            # A write held back by the write budget is ordinary operation.
            "climate.waiting": "ok",
        }


class TestTheSensor:
    def test_the_sensor_publishes_the_room_and_each_trv(self):
        trv = make_trv("climate.a")
        trv.refused_valve_writes = 1
        bt = _thermostat(trv)
        bt.unique_id = "bt"
        bt.device_info = None
        sensor = BetterThermostatTrvStatusSensor(bt)

        sensor._update_state()

        assert sensor.native_value == "valve_refused"
        assert sensor.extra_state_attributes == {
            "trvs": {
                "climate.a": {"status": "valve_refused", "refused_valve_writes": 1}
            }
        }
        assert sensor.options == [status.value for status in TrvStatus]


@pytest.mark.parametrize(
    ("state", "reports"),
    [
        (None, False),
        (State("number.offset", STATE_UNAVAILABLE), False),
        (State("number.offset", "abc"), False),
        (
            State("number.offset", "-128", {"reserved_values": {-128: "external"}}),
            False,
        ),
        (State("number.offset", "0"), True),
        (State("number.offset", "-1.5"), True),
    ],
)
def test_only_a_number_a_live_entity_holds_confirms_an_offset(state, reports):
    """The 0.0 an adapter falls back to confirms no offset write."""
    assert _offset_entity_reports_an_offset(state) is reports
