"""No call for heat must stand every calibration mode down.

When the outdoor or weather check finds no call for heat, the control cycle
switches every TRV off, just as an open window does. A controller that keeps
stepping then plans and learns against a room its valve cannot reach: it
commands an opening that never arrives, reads the room's missing answer as a
load and winds up its integral on it. The modes are held side by side against
one scenario, as for the contacts, so none of them reads a narrower flag than
its siblings.
"""

from __future__ import annotations

from typing import Any

import pytest

from custom_components.better_thermostat.calibration import (
    _compute_mpc_balance,
    _compute_mpc_v2_balance,
    _compute_pid_balance,
    _compute_tpi_balance,
)
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    compute as mpc_v2_compute,
)
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from tests.unit.test_contact_gates_controllers import (
    _bt,
    _commanded_valve_percent,
    _valve_trv,
)
from tests.unit.test_pause_learning import _held, _wall_clock

CONTROLLERS = [
    pytest.param(CalibrationMode.MPC_CALIBRATION, _compute_mpc_balance, id="mpc"),
    pytest.param(CalibrationMode.TPI_CALIBRATION, _compute_tpi_balance, id="tpi"),
    pytest.param(
        CalibrationMode.MPC_V2_CALIBRATION, _compute_mpc_v2_balance, id="mpc_v2"
    ),
    pytest.param(CalibrationMode.PID_CALIBRATION, _compute_pid_balance, id="pid"),
]


@pytest.mark.parametrize("call_for_heat", [True, False])
@pytest.mark.parametrize(("mode", "dispatch"), CONTROLLERS)
def test_only_a_call_for_heat_lets_a_controller_command_heat(
    mode: CalibrationMode, dispatch: Any, call_for_heat: bool
) -> None:
    """A cold room gets a valve opening exactly while heat is called for."""
    trvs = {"climate.solo": _valve_trv("climate.solo", mode)}
    bt = _bt(trvs, window_open=False, door_open=False, call_for_heat=call_for_heat)

    output, _ = dispatch(bt, "climate.solo")
    commanded = _commanded_valve_percent(
        output, trvs["climate.solo"].calibration_balance
    )

    assert bool(commanded) is call_for_heat, (
        f"{mode} commanded {commanded}% valve opening with call_for_heat="
        f"{call_for_heat}"
    )


def _setpoint_steered_trv(entity_id: str) -> Trv:
    """Build an MPC v2 TRV that BT steers through its setpoint."""
    trv = _valve_trv(entity_id, CalibrationMode.MPC_V2_CALIBRATION)
    trv.advanced = {**trv.advanced, "calibration": CalibrationOutput.TARGET_TEMP_BASED}
    return trv


def _closed_valve_trv(entity_id: str) -> Trv:
    """Build a direct-valve MPC v2 TRV that reports its valve closed."""
    trv = _valve_trv(entity_id, CalibrationMode.MPC_V2_CALIBRATION)
    trv.valve_position = 0.0
    return trv


@pytest.mark.parametrize(
    "build_trv",
    [
        pytest.param(_setpoint_steered_trv, id="setpoint_steered"),
        pytest.param(_closed_valve_trv, id="direct_valve_closed"),
    ],
)
def test_mpc_v2_learns_nothing_while_no_heat_is_called_for(build_trv: Any) -> None:
    """The disturbance estimate and the integral hold while the TRVs are off.

    The room sits just below its target, inside the integral's error band,
    and does not warm up: with the TRVs off nothing can warm it. A controller
    that keeps stepping takes that for a heat loss and integrates the error.
    """
    trvs = {"climate.solo": build_trv("climate.solo")}
    bt = _bt(trvs, window_open=False, door_open=False)
    bt.room_temperature = bt.heat_target_temperature - 0.3
    wall, clock = _wall_clock(mpc_v2_compute, 1_000_000.0)
    with clock:
        for _ in range(3):
            assert _compute_mpc_v2_balance(bt, "climate.solo")[0] is not None
            wall[0] += 300.0
        (state,) = bt.state_mgr._mpc_v2.values()
        before = _held(state)

        bt.call_for_heat = False
        for _ in range(24):
            output, _ = _compute_mpc_v2_balance(bt, "climate.solo")
            assert output is None
            wall[0] += 300.0

    assert _held(state) == before
    assert state.controller is not None
    assert state.controller.paused
    assert trvs["climate.solo"].calibration_balance is None
