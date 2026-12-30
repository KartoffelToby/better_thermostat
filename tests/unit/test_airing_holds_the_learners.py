"""What an airing holds, and what it leaves to the heating.

While a contact is open or the room recovers from it, no learner of a
lasting value takes a reading. What PID and MPC v2 regulate with goes on, so
their valves do what they did before the rule. MPC Predictive's valve can
differ: ``test_valve_in_the_recovery.py`` says how.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, replace
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any
from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACMode
import pytest

from custom_components.better_thermostat.calibration import (
    _compute_mpc_balance,
    _compute_mpc_v2_balance,
    _compute_pid_balance,
    _learn_disturbance_profile,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.core.fsm.contact_recovery import (
    ContactReading,
    ContactRecovery,
    step,
)
from custom_components.better_thermostat.utils.calibration import mpc as mpc_module
from custom_components.better_thermostat.utils.calibration.disturbance_profile import (
    DisturbanceProfile,
)
from custom_components.better_thermostat.utils.calibration.mpc import (
    MpcState,
    build_mpc_key,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    compute as mpc_v2_compute,
)
from custom_components.better_thermostat.utils.calibration.pid import (
    PIDState,
    build_pid_loop_key,
)
from custom_components.better_thermostat.utils.const import CalibrationMode
from custom_components.better_thermostat.utils.controlling import compute_control_cycle
from custom_components.better_thermostat.utils.weather import DampedSource
from tests.factories import ThermostatStandIn, make_snapshot, make_state
from tests.unit.test_contact_gates_controllers import _InMemoryStateManager, _valve_trv

ENTITY_ID = "climate.solo"
TARGET = 21.0
START = 1_000_000.0
CYCLE_SECONDS = 300.0
AIRED_SECONDS = 81 * 60.0
OPEN = ContactReading(reported_open=True, confirmed_open=True)
CLOSED = ContactReading(reported_open=False, confirmed_open=False)


def _just_aired() -> ContactRecovery:
    """Return the recovery of a room whose window closed at ``START``."""
    return step(step(ContactRecovery(), OPEN, START - AIRED_SECONDS), CLOSED, START)


@dataclass
class Room:
    """A room one calibration mode controls, cycle by cycle."""

    mode: CalibrationMode
    dispatch: Callable[[Any, str], Any]
    recovery: ContactRecovery

    def __post_init__(self) -> None:
        """Build the thermostat around one TRV with a writable valve."""
        bt = ThermostatStandIn()
        bt.device_name = "Test BT"
        bt.hass = None
        bt.clock = FakeClock(monotonic_value=START)
        bt.contact_recovery = self.recovery
        bt.heat_target_temperature = TARGET
        bt.room_temperature = 20.7
        bt.room_temperature_filtered = None
        bt.temperature_slope = 0.0
        bt.tolerance = 0.0
        bt.contact_open = False
        bt.call_for_heat = True
        bt.bt_hvac_mode = HVACMode.HEAT
        bt.kernel_state = make_state()
        bt.off_temperature = 20.0
        bt.outdoor_source = DampedSource()
        bt.weather_source = DampedSource()
        bt.unique_id = None
        bt.outdoor_sensor_entity_id = None
        bt.weather_entity_id = None
        bt.flow_sensor_entity_id = None
        bt.real_trvs = {ENTITY_ID: _valve_trv(ENTITY_ID, self.mode)}
        bt.state_mgr = _InMemoryStateManager()
        self.bt = bt
        self.openings: list[float | None] = []

    def run(self, cycles: int, room: Callable[[int], float]) -> None:
        """Run control cycles every five minutes; ``room`` names each reading."""
        clock = self.bt.clock
        with (
            patch.object(mpc_module, "time", side_effect=clock.monotonic),
            patch.object(mpc_v2_compute, "time", side_effect=clock.monotonic),
            patch.object(mpc_module.random, "random", return_value=1.0),
        ):
            for index in range(cycles):
                self.bt.room_temperature = room(index)
                self.dispatch(self.bt, ENTITY_ID)
                balance = self.bt.real_trvs[ENTITY_ID].calibration_balance
                self.openings.append(balance and balance["valve_percent"])
                self.bt.kernel_state = replace(
                    self.bt.kernel_state, last_control_monotonic=clock.monotonic()
                )
                clock.advance(CYCLE_SECONDS)


def _warming(index: int) -> float:
    return round(18.2 + min(index, 5) * 0.5, 1)


def _mpc_room(recovery: ContactRecovery) -> tuple[Room, MpcState]:
    room = Room(CalibrationMode.MPC_CALIBRATION, _compute_mpc_balance, recovery)
    state = MpcState(gain_est=0.05, loss_est=0.01, ka_est=0.0005, last_percent=60.0)
    room.bt.state_mgr.set_mpc(build_mpc_key(room.bt, ENTITY_ID), state)
    return room, state


def _mpc_v2_room(recovery: ContactRecovery) -> Room:
    return Room(CalibrationMode.MPC_V2_CALIBRATION, _compute_mpc_v2_balance, recovery)


def _pid_room(recovery: ContactRecovery) -> Room:
    room = Room(CalibrationMode.PID_CALIBRATION, _compute_pid_balance, recovery)
    room.bt.state_mgr.set_pid(
        build_pid_loop_key(room.bt, ENTITY_ID),
        PIDState(pid_integral=8.0, pid_kp=60.0, pid_ki=0.01, pid_kd=2000.0),
    )
    return room


def test_the_mpc_model_of_the_room_stays_as_it_is_in_the_recovery():
    """A room its walls heat does not show how strong the radiator is."""
    recovering, held = _mpc_room(_just_aired())
    recovering.run(12, _warming)
    assert (held.gain_est, held.loss_est, held.ka_est) == (0.05, 0.01, 0.0005)
    assert (held.gain_learn_count, held.loss_learn_count) == (0, 0)

    rested, learned = _mpc_room(ContactRecovery())
    rested.run(12, _warming)
    assert (learned.gain_est, learned.loss_est) != (0.05, 0.01)


def test_the_first_mpc_learning_interval_starts_after_the_recovery():
    """An interval counts from its first reading, and that one was too early.

    The last cycle of the recovery runs one minute before its end. The next
    cycle ends the hold and starts the interval; it is not measured from the
    cycle before.
    """
    room, state = _mpc_room(_just_aired())
    room.bt.clock.advance(AIRED_SECONDS - 60.0)

    room.run(2, lambda index: 18.2 + index * 0.4)

    assert state.gain_learn_count == 0
    assert state.last_learn_time == START + AIRED_SECONDS - 60.0 + CYCLE_SECONDS


def test_the_disturbance_baseline_stays_as_it_is_in_the_recovery():
    """The walls' heat is not what the room usually gains."""
    recovering = _mpc_v2_room(_just_aired())
    recovering.run(12, _warming)
    assert recovering.bt.anomaly_evidence.disturbance_baseline_kelvin_per_min == 0.0

    rested = _mpc_v2_room(ContactRecovery())
    rested.run(12, _warming)
    assert rested.bt.anomaly_evidence.disturbance_baseline_kelvin_per_min != 0.0


def test_the_heating_shortfall_stays_as_it_is_in_the_recovery():
    """A radiator with the walls' help is not stronger than the model says."""
    recovering = _mpc_v2_room(_just_aired())
    recovering.run(12, _warming)
    assert any(recovering.openings)
    assert recovering.bt.anomaly_evidence.heating_shortfall.heating_seconds == 0.0

    rested = _mpc_v2_room(ContactRecovery())
    rested.run(12, _warming)
    assert rested.bt.anomaly_evidence.heating_shortfall.heating_seconds > 0.0


def test_a_found_loss_does_not_teach_the_shortfall_in_the_recovery():
    """Before the shortfall is learned a found loss does not stop it; an airing does."""

    def _with_a_found_loss(recovery: ContactRecovery) -> Room:
        room = _mpc_v2_room(recovery)
        room.bt.learning_held = True
        room.bt.anomaly_evidence.commit_cycle(
            make_snapshot(now_monotonic=START),
            AnomalyState(
                parasitic_loss=FaultSlot(
                    phase=FaultPhase.ACTIVE, since=START, active_since=START
                )
            ),
            addressed_trvs=(),
        )
        room.run(12, _warming)
        return room

    recovering = _with_a_found_loss(_just_aired())
    assert recovering.bt.anomaly_evidence.heating_shortfall.heating_seconds == 0.0

    rested = _with_a_found_loss(ContactRecovery())
    assert rested.bt.anomaly_evidence.heating_shortfall.heating_seconds > 0.0


@pytest.mark.parametrize("recovering", [True, False])
def test_the_residual_statistics_are_told_of_the_recovery(recovering):
    """What the room usually does is not read off a room that recovers."""
    bt = ThermostatStandIn()
    bt.hass = None
    bt.clock = FakeClock(monotonic_value=START)
    bt.contact_recovery = _just_aired() if recovering else ContactRecovery()
    bt.kernel_state = make_state()
    snapshot = make_snapshot(now_monotonic=START)
    with (
        patch(
            "custom_components.better_thermostat.utils.controlling.build_snapshot",
            return_value=snapshot,
        ),
        patch.object(bt.anomaly_evidence, "commit_cycle") as commit,
    ):
        compute_control_cycle(bt, record=False)

    assert commit.call_args.kwargs["learning_held"] is recovering


@pytest.mark.parametrize("build", [_mpc_v2_room, _pid_room])
def test_the_valve_does_the_same_as_without_the_recovery(build):
    """PID and MPC v2 go on correcting themselves; only learning waits."""
    recovering = build(_just_aired())
    recovering.run(24, _warming)
    rested = build(ContactRecovery())
    rested.run(24, _warming)

    assert len(set(rested.openings)) > 1
    assert recovering.openings == rested.openings


def test_the_disturbance_profile_stays_as_it_is_in_the_recovery():
    """The walls' heat is no gain the room gets at this hour of the week."""
    now = datetime(2026, 1, 12, 12, 0, tzinfo=UTC)
    diagnostics = SimpleNamespace(D_hat_K_per_min=0.02, disturbance_at_bound=False)

    def _profiles(recovery: ContactRecovery) -> MagicMock:
        room = _mpc_v2_room(recovery)
        room.bt.hourly_forecast = None
        room.bt.state_mgr = MagicMock()
        room.bt.state_mgr.get_disturbance_profile.return_value = DisturbanceProfile()
        _learn_disturbance_profile(room.bt, "room", diagnostics, now)
        return room.bt.state_mgr.set_disturbance_profile

    _profiles(_just_aired()).assert_not_called()
    _profiles(ContactRecovery()).assert_called_once()
