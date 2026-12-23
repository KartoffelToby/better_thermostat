"""Tests that MPC calibration reads and writes state through the state manager."""

from unittest.mock import MagicMock, patch

from homeassistant.const import UnitOfTemperature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.calibration import _compute_mpc_balance
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.utils.calibration.mpc import (
    MpcState,
    build_mpc_group_key,
    build_mpc_key,
)
from tests.factories import ThermostatStandIn, make_state, trv_record


class _MpcStateStub:
    """Minimal stand-in for the state manager's MPC accessors."""

    def __init__(self) -> None:
        self.mpc: dict[str, MpcState] = {}

    @property
    def state(self):
        return self

    def get_mpc(self, key: str) -> MpcState:
        """Return the stored state for ``key``, creating it on first access."""
        return self.mpc.setdefault(key, MpcState())

    def set_mpc(self, key: str, mpc: MpcState) -> None:
        """Store ``mpc`` under ``key``."""
        self.mpc[key] = mpc


def _make_bt(state_mgr: _MpcStateStub) -> ThermostatStandIn:
    """Return a BetterThermostat mock wired for a single heating TRV."""
    bt = ThermostatStandIn()
    bt.kernel_state = make_state()
    bt.clock = FakeClock()
    bt.device_name = "Test BT"
    bt.unique_id = "uid"
    bt.heat_target_temperature = 22.0
    bt.room_temperature = 20.0
    bt.room_temperature_filtered = None
    bt.temperature_slope = 0.0
    bt.tolerance = 0.0
    bt.distribute_valve_by_trv_temperature = False
    bt.window_open = False
    bt.contact_open = False
    bt.call_for_heat = True
    bt.bt_hvac_mode = "heat"
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.hass.states.get.return_value = None
    bt.real_trvs = {
        "climate.trv": trv_record(
            entity_id="climate.trv",
            advanced={},
            current_temperature=21.0,
            min_temp=5.0,
            max_temp=30.0,
        )
    }
    bt.state_mgr = state_mgr
    return bt


def test_mpc_balance_persists_state_in_state_manager() -> None:
    """The computed MPC state lands in the state manager under the MPC key."""
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)

    _compute_mpc_balance(bt, "climate.trv")

    key = build_mpc_key(bt, "climate.trv")
    assert key in state_mgr.mpc
    assert state_mgr.mpc[key].last_integration_ts > 0.0


def test_mpc_balance_handles_multiple_trvs() -> None:
    """Multi-TRV setups aggregate TRV temperatures via attribute access."""
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)
    bt.real_trvs["climate.trv2"] = trv_record(
        entity_id="climate.trv2",
        advanced={},
        current_temperature=23.5,
        min_temp=5.0,
        max_temp=30.0,
    )

    payload, skipped = _compute_mpc_balance(bt, "climate.trv")

    assert skipped is False
    assert payload is not None
    assert build_mpc_group_key(bt) in state_mgr.mpc


def test_mpc_balance_threads_the_same_state_across_calls() -> None:
    """Repeated calls keep accumulating on the state manager's state object."""
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)
    key = build_mpc_key(bt, "climate.trv")

    _compute_mpc_balance(bt, "climate.trv")
    first = state_mgr.mpc[key]

    _compute_mpc_balance(bt, "climate.trv")
    assert state_mgr.mpc[key] is first


def test_mpc_sanitized_state_is_persisted_when_compute_raises() -> None:
    """The healed state replaces the poisoned one even on a compute failure.

    Without this, the poisoned entry stays on disk and is re-healed on
    every cycle for as long as the compute keeps failing.
    """
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)
    key = build_mpc_key(bt, "climate.trv")
    state_mgr.mpc[key] = MpcState(last_percent=float("nan"))

    with patch(
        "custom_components.better_thermostat.calibration.compute_mpc",
        side_effect=ValueError("boom"),
    ):
        payload, supports_valve = _compute_mpc_balance(bt, "climate.trv")

    assert payload is None
    assert supports_valve is False
    stored = state_mgr.mpc[key]
    assert stored.last_percent is None  # sanitized default, not NaN


def test_mpc_failed_compute_on_a_healthy_state_leaves_the_store_alone() -> None:
    """Only a healed state is written back after a failed compute."""
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)
    healthy = state_mgr.get_mpc(build_mpc_key(bt, "climate.trv"))
    state_mgr.set_mpc = MagicMock(wraps=state_mgr.set_mpc)

    with patch(
        "custom_components.better_thermostat.calibration.compute_mpc",
        side_effect=ValueError("boom"),
    ):
        payload, _ = _compute_mpc_balance(bt, "climate.trv")

    assert payload is None
    state_mgr.set_mpc.assert_not_called()
    assert state_mgr.mpc[build_mpc_key(bt, "climate.trv")] is healthy


def test_mpc_balance_clamps_a_trv_to_its_own_max_opening() -> None:
    """A TRV's share of the group command stops at its own ``valve_max_opening``.

    The controller is held to the widest cap of the group, so the group
    command can lie above a narrower TRV's limit. Without direct valve control that share
    becomes a setpoint or offset, so no later write path clamps it.
    """
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)
    bt.heat_target_temperature = 25.0
    bt.room_temperature = 15.0
    bt.real_trvs["climate.trv"] = trv_record(
        entity_id="climate.trv",
        advanced={},
        current_temperature=15.0,
        min_temp=5.0,
        max_temp=30.0,
        valve_max_opening=40.0,
    )
    bt.real_trvs["climate.trv2"] = trv_record(
        entity_id="climate.trv2",
        advanced={},
        current_temperature=22.0,
        min_temp=5.0,
        max_temp=30.0,
    )

    payload, _ = _compute_mpc_balance(bt, "climate.trv")

    assert payload is not None
    balance = bt.real_trvs["climate.trv"].calibration_balance
    assert balance is not None
    # The group command exceeds the cold TRV's cap, so the clamp is exercised.
    assert balance["debug"]["group_valve_pct"] > 40.0
    assert balance["valve_percent"] == 40
    assert payload.valve_percent == 40


def test_mpc_balance_holds_a_group_only_to_its_widest_cap() -> None:
    """A TRV capped low does not cap the TRVs of its group that are not.

    The capped TRV is the warmest, so a controller held to the warmest TRV's
    cap would hold every TRV of the group to it.
    """
    state_mgr = _MpcStateStub()
    bt = _make_bt(state_mgr)
    bt.heat_target_temperature = 25.0
    bt.room_temperature = 15.0
    bt.real_trvs["climate.trv"] = trv_record(
        entity_id="climate.trv",
        advanced={},
        current_temperature=15.0,
        min_temp=5.0,
        max_temp=30.0,
    )
    bt.real_trvs["climate.trv2"] = trv_record(
        entity_id="climate.trv2",
        advanced={},
        current_temperature=22.0,
        min_temp=5.0,
        max_temp=30.0,
        valve_max_opening=40.0,
    )

    payload, _ = _compute_mpc_balance(bt, "climate.trv")

    assert payload is not None
    assert payload.valve_percent > 40


def _group_split_by_trv_temperature(split: bool) -> ThermostatStandIn:
    """Return a two-TRV group whose TRVs read 20 °C and 21.5 °C."""
    bt = _make_bt(_MpcStateStub())
    bt.heat_target_temperature = 20.5
    bt.distribute_valve_by_trv_temperature = split
    bt.devices_released = False
    bt.released_trvs = set()
    bt.real_trvs["climate.trv"] = trv_record(
        entity_id="climate.trv",
        advanced={},
        current_temperature=20.0,
        min_temp=5.0,
        max_temp=30.0,
    )
    bt.real_trvs["climate.trv2"] = trv_record(
        entity_id="climate.trv2",
        advanced={},
        current_temperature=21.5,
        min_temp=5.0,
        max_temp=30.0,
    )
    states = {
        entity_id: State(
            entity_id, "heat", {"current_temperature": trv.current_temperature}
        )
        for entity_id, trv in bt.real_trvs.items()
    }
    bt.hass.states.get.side_effect = states.get
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    return bt


@pytest.mark.parametrize(("split", "boost"), [(True, 12.0), (False, 0.0)])
def test_mpc_balance_splits_a_group_by_trv_temperature_only_when_asked(split, boost):
    """With the split on, the TRV 1.5 K colder than its partner gets 12 % more."""
    bt = _group_split_by_trv_temperature(split)

    _compute_mpc_balance(bt, "climate.trv")
    balance = bt.real_trvs["climate.trv"].calibration_balance

    assert balance is not None
    group = balance["debug"]["group_valve_pct"]
    assert 0.0 < group < 100.0 - boost
    assert balance["debug"]["distributed_valve_pct"] == pytest.approx(group + boost)
