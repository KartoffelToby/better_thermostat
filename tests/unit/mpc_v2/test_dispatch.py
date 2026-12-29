"""Integration-level tests for ``_compute_mpc_v2_balance`` dispatch.

Covers the multi-TRV branch (group key, one command for every TRV)
that the controller-level tests can't exercise — the dispatcher reads
``self.real_trvs``, ``self.heat_target_temperature`` and friends off the BT entity.
"""

from __future__ import annotations

from dataclasses import replace
from types import SimpleNamespace
from typing import Any, Literal
from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.const import STATE_UNAVAILABLE, UnitOfTemperature
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.calibration import _compute_mpc_v2_balance
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.calibration.disturbance_profile import (
    DisturbanceProfile,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Params,
    MpcV2State,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
    MpcV2PlantPreset,
)
from custom_components.better_thermostat.utils.telemetry import MpcV2Balance
from custom_components.better_thermostat.utils.weather import DampedSource
from tests.factories import NeverAiredRoom, trv_record


class _FakeStateManager:
    """In-memory stand-in for the dispatcher's StateManager dependency.

    Holds the live MPC v2 controller state by key across calls so the
    multi-TRV group test sees the controller the first dispatch advanced when
    the second dispatch reads it.
    """

    def __init__(self) -> None:
        """Start with an empty per-key live MPC v2 state store."""
        self._mpc_v2_live: dict[str, MpcV2State] = {}

    def get_mpc_v2_live(self, key: str, params: MpcV2Params) -> MpcV2State:
        """Return the live state for key, creating a fresh one on first use."""
        live = self._mpc_v2_live.get(key)
        if live is None:
            live = MpcV2State()
            self._mpc_v2_live[key] = live
        return live

    def set_mpc_v2_live(self, key: str, state: MpcV2State) -> None:
        """Store the live MPC v2 state for key."""
        self._mpc_v2_live[key] = state


def _published_balance(trv: Trv) -> MpcV2Balance:
    """Return the MPC v2 balance the dispatcher published on the TRV."""
    balance = trv.calibration_balance
    assert balance is not None
    assert balance["controller"] == CalibrationMode.MPC_V2_CALIBRATION
    return balance


def _debug_number(
    balance: MpcV2Balance, key: Literal["group_valve_pct", "distributed_valve_pct"]
) -> float:
    """Read one valve share of the balance's debug payload."""
    return balance["debug"][key]


def _make_bt(*, real_trvs: dict[str, Trv], unique_id: str = "bt_test") -> Any:
    """Build a minimal BT-shaped namespace good enough for the dispatcher."""
    return NeverAiredRoom(
        real_trvs=real_trvs,
        heat_target_temperature=21.0,
        room_temperature=19.5,
        learning_held=False,
        room_temperature_filtered=None,
        tolerance=0.0,
        distribute_valve_by_trv_temperature=False,
        devices_released=False,
        released_trvs=set(),
        temperature_slope=None,
        window_open=False,
        door_open=False,
        # The real entity derives these from both contacts; the dispatcher
        # reads the combined flags, so the stand-in has to carry them too.
        contact_open=False,
        call_for_heat=True,
        contact_sensed_open=False,
        kernel_state=SimpleNamespace(
            control_mode=SimpleNamespace(mode=ControlMode.OPTIMAL),
            quiet_valve=None,
            anomaly_detection=False,
            anomaly_suppression=False,
            anomaly=AnomalyState(),
        ),
        device_name="BT_TEST",
        bt_hvac_mode=HVACMode.HEAT,
        heating_power=0.04,
        heat_loss_rate=0.02,
        outdoor_sensor_entity_id=None,
        flow_sensor_entity_id=None,
        weather_entity_id=None,
        outdoor_source=DampedSource(),
        off_temperature=20.0,
        weather_source=DampedSource(),
        hass=None,
        unique_id=unique_id,
        device_id="bt_test_device",
        entry_id="bt_test_entry",
        state_mgr=_FakeStateManager(),
        anomaly_evidence=AnomalyEvidenceTracker(),
        clock=FakeClock(monotonic_value=1_000_000.0),
        schedule_save_state=MagicMock(),
        dispatched_control_cycle=None,
    )


def _make_trv(
    entity_id: str,
    *,
    current_temperature: float | None,
    supports_valve: bool,
    max_temp: float = 30.0,
    valve_max_opening: float = 100.0,
) -> Trv:
    """Build a Trv configured for MPC v2 calibration."""
    return trv_record(
        entity_id=entity_id,
        current_temperature=current_temperature,
        valve_max_opening=valve_max_opening,
        advanced={
            "calibration": (
                CalibrationOutput.DIRECT_VALVE_BASED
                if supports_valve
                else CalibrationOutput.TARGET_TEMP_BASED
            ),
            "calibration_mode": CalibrationMode.MPC_V2_CALIBRATION,
            "mpc_v2_plant_preset": MpcV2PlantPreset.AUTO,
        },
        valve_position_writable=supports_valve,
        valve_position_entity="number.trv_valve" if supports_valve else None,
        max_temp=max_temp,
    )


def test_multi_trv_gives_every_trv_the_group_valve() -> None:
    """A cold and a warm TRV both get the group command as their opening."""
    real_trvs = {
        "climate.living_cold": _make_trv(
            "climate.living_cold", current_temperature=19.0, supports_valve=True
        ),
        "climate.living_warm": _make_trv(
            "climate.living_warm", current_temperature=21.0, supports_valve=True
        ),
    }
    bt = _make_bt(real_trvs=real_trvs)

    # Dispatch each TRV. Outside a control cycle each dispatch is a step of
    # the group controller of its own, so each TRV's share is compared with
    # the group command of its own dispatch.
    out_cold, _ = _compute_mpc_v2_balance(bt, "climate.living_cold")
    out_warm, _ = _compute_mpc_v2_balance(bt, "climate.living_warm")

    assert out_cold is not None and out_warm is not None
    cal_cold = _published_balance(real_trvs["climate.living_cold"])
    cal_warm = _published_balance(real_trvs["climate.living_warm"])

    # Both TRVs report a v2 group command so telemetry surfaces v2 attrs.
    assert cal_cold["debug"]["controller_version"] == "v2"
    assert cal_warm["debug"]["controller_version"] == "v2"

    # Neither TRV's reading moves its share off the group command.
    for cal in (cal_cold, cal_warm):
        assert _debug_number(cal, "distributed_valve_pct") == _debug_number(
            cal, "group_valve_pct"
        )


def test_multi_trv_clamps_to_per_trv_max_opening() -> None:
    """A TRV with a lower cap is clamped to its own configured max opening.

    The controller is held to the widest cap of the group, so the group
    command can lie above a narrower TRV's limit; the dispatcher must clamp the per-TRV
    command to that TRV's ``valve_max_opening``.
    """
    real_trvs = {
        "climate.living_cold": _make_trv(
            "climate.living_cold",
            current_temperature=15.0,
            supports_valve=True,
            valve_max_opening=40.0,
        ),
        "climate.living_warm": _make_trv(
            "climate.living_warm", current_temperature=22.0, supports_valve=True
        ),
    }
    bt = _make_bt(real_trvs=real_trvs)
    bt.heat_target_temperature = 25.0
    bt.room_temperature = 15.0

    out_cold, _ = _compute_mpc_v2_balance(bt, "climate.living_cold")

    assert out_cold is not None
    cal_cold = _published_balance(real_trvs["climate.living_cold"])
    # The group command exceeds the cold TRV's cap, so the clamp is exercised.
    assert _debug_number(cal_cold, "group_valve_pct") > 40.0
    assert cal_cold["valve_percent"] == 40
    assert out_cold.valve_percent == 40


def test_one_trvs_cap_does_not_hold_back_the_others() -> None:
    """A TRV capped low does not cap the TRVs of its group that are not.

    The capped TRV is the warmest, so a controller held to the warmest TRV's
    cap would hold every TRV of the group to it.
    """
    real_trvs = {
        "climate.living_cold": _make_trv(
            "climate.living_cold", current_temperature=15.0, supports_valve=True
        ),
        "climate.living_warm": _make_trv(
            "climate.living_warm",
            current_temperature=22.0,
            supports_valve=True,
            valve_max_opening=40.0,
        ),
    }
    bt = _make_bt(real_trvs=real_trvs)
    bt.heat_target_temperature = 25.0
    bt.room_temperature = 15.0

    out_cold, _ = _compute_mpc_v2_balance(bt, "climate.living_cold")
    out_warm, _ = _compute_mpc_v2_balance(bt, "climate.living_warm")

    assert out_cold is not None and out_warm is not None
    assert out_cold.valve_percent > 40
    assert out_warm.valve_percent == 40


def test_group_controller_steps_once_per_control_cycle(monkeypatch) -> None:
    """Every TRV of a group takes the command of the cycle's one step.

    The second TRV is dispatched past the controller's next re-plan and after
    the room cooled, so a step of its own would plan a different command.
    """
    from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
        compute as compute_module,
    )

    clock = [1_700_000_000.0]
    monkeypatch.setattr(compute_module, "time", lambda: clock[0])
    seen = _capture_controller_input(monkeypatch)
    real_trvs = {
        "climate.living_a": _make_trv(
            "climate.living_a", current_temperature=19.0, supports_valve=True
        ),
        "climate.living_b": _make_trv(
            "climate.living_b", current_temperature=19.0, supports_valve=True
        ),
    }
    bt = _make_bt(real_trvs=real_trvs)
    bt.dispatched_control_cycle = object()

    out_a, _ = _compute_mpc_v2_balance(bt, "climate.living_a")
    clock[0] += 400.0
    bt.room_temperature = 17.0
    out_b, _ = _compute_mpc_v2_balance(bt, "climate.living_b")

    assert out_a is not None and out_b is not None
    assert len(seen) == 1
    assert out_b.valve_percent == out_a.valve_percent

    bt.dispatched_control_cycle = object()
    out_next, _ = _compute_mpc_v2_balance(bt, "climate.living_a")

    assert out_next is not None
    assert len(seen) == 2
    assert out_next.valve_percent != out_a.valve_percent


def test_a_cycles_group_command_is_held_to_each_trvs_own_cap(monkeypatch) -> None:
    """The cycle's one command reaches each TRV held to that TRV's own cap.

    The controller is held to a 90 % command. The first TRV dispatched is the
    one capped low, so a cycle that kept its capped command would hold the
    second TRV to that cap as well.
    """
    from custom_components.better_thermostat import calibration

    real_compute = calibration.compute_mpc_v2
    steps: list[Any] = []

    def _fixed_command(inp, params, state=None, **kwargs):
        steps.append(inp)
        output, new_state = real_compute(inp, params, state=state, **kwargs)
        assert output is not None
        return replace(output, valve_percent=90), new_state

    monkeypatch.setattr(calibration, "compute_mpc_v2", _fixed_command)
    real_trvs = {
        "climate.living_a": _make_trv(
            "climate.living_a",
            current_temperature=15.0,
            supports_valve=True,
            valve_max_opening=40.0,
        ),
        "climate.living_b": _make_trv(
            "climate.living_b",
            current_temperature=15.0,
            supports_valve=True,
            valve_max_opening=80.0,
        ),
    }
    bt = _make_bt(real_trvs=real_trvs)
    bt.dispatched_control_cycle = object()

    out_a, _ = _compute_mpc_v2_balance(bt, "climate.living_a")
    out_b, _ = _compute_mpc_v2_balance(bt, "climate.living_b")

    assert out_a is not None and out_b is not None
    assert len(steps) == 1
    assert out_a.valve_percent == 40
    assert out_b.valve_percent == 80


def test_single_trv_passes_the_group_valve_through() -> None:
    """One TRV ⇒ group == per-TRV."""
    real_trvs = {
        "climate.solo": _make_trv(
            "climate.solo", current_temperature=19.0, supports_valve=True
        )
    }
    bt = _make_bt(real_trvs=real_trvs)

    out, supports = _compute_mpc_v2_balance(bt, "climate.solo")
    assert out is not None
    assert supports is True

    cal = _published_balance(real_trvs["climate.solo"])
    assert cal["debug"]["group_valve_pct"] == cal["debug"]["distributed_valve_pct"]
    assert cal["debug"]["controller_version"] == "v2"


def test_hvac_off_returns_none() -> None:
    """HVAC OFF commands nothing."""
    real_trvs = {
        "climate.x": _make_trv(
            "climate.x", current_temperature=19.0, supports_valve=True
        )
    }
    bt = _make_bt(real_trvs=real_trvs)
    bt.bt_hvac_mode = HVACMode.OFF

    out, supports = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is None
    assert supports is False
    assert real_trvs["climate.x"].calibration_balance is None


def test_a_group_takes_its_room_size_from_a_trv_that_runs_mpc_v2() -> None:
    """A TRV in another mode does not show the room size, so it sets none."""
    real_trvs = {
        entity_id: _make_trv(entity_id, current_temperature=19.0, supports_valve=True)
        for entity_id in ("climate.living_a", "climate.living_b", "climate.living_c")
    }
    first, second, third = real_trvs.values()
    first.advanced["calibration_mode"] = CalibrationMode.PID_CALIBRATION
    first.advanced["mpc_v2_plant_preset"] = MpcV2PlantPreset.LARGE_ROOM
    second.advanced["mpc_v2_plant_preset"] = MpcV2PlantPreset.SMALL_ROOM
    third.advanced["mpc_v2_plant_preset"] = MpcV2PlantPreset.MEDIUM_ROOM
    bt = _make_bt(real_trvs=real_trvs)

    with patch(
        "custom_components.better_thermostat.calibration.make_plant_prior",
        wraps=make_plant_prior,
    ) as prior:
        _compute_mpc_v2_balance(bt, "climate.living_c")

    prior.assert_called_once_with(MpcV2PlantPreset.SMALL_ROOM)


def test_hvac_off_pauses_the_controller_with_the_valve_closed() -> None:
    """A room switched off pauses the controller as an open window does."""
    real_trvs = {
        "climate.x": _make_trv(
            "climate.x", current_temperature=19.0, supports_valve=True
        )
    }
    bt = _make_bt(real_trvs=real_trvs)
    out, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is not None and out.valve_percent > 0
    bt.bt_hvac_mode = HVACMode.OFF

    _compute_mpc_v2_balance(bt, "climate.x")

    (live,) = bt.state_mgr._mpc_v2_live.values()
    assert live.controller is not None
    assert live.controller.paused
    assert live.controller._u_history[-1] == 0.0


@pytest.mark.parametrize(
    "stops_heating",
    [{"bt_hvac_mode": HVACMode.OFF}, {"contact_open": True}, {"call_for_heat": False}],
    ids=["off", "contact_open", "no_call_for_heat"],
)
def test_a_group_that_stops_heating_mid_cycle_drops_the_cycles_command(
    stops_heating,
) -> None:
    """The TRVs dispatched after the room stopped heating get no opening."""
    real_trvs = {
        entity_id: _make_trv(entity_id, current_temperature=19.0, supports_valve=True)
        for entity_id in ("climate.living_a", "climate.living_b")
    }
    bt = _make_bt(real_trvs=real_trvs)
    bt.dispatched_control_cycle = object()
    out_a, _ = _compute_mpc_v2_balance(bt, "climate.living_a")
    assert out_a is not None and out_a.valve_percent > 0
    for name, value in stops_heating.items():
        setattr(bt, name, value)

    out_b, supports = _compute_mpc_v2_balance(bt, "climate.living_b")

    assert out_b is None
    assert supports is False
    assert real_trvs["climate.living_b"].calibration_balance is None
    (live,) = bt.state_mgr._mpc_v2_live.values()
    assert live.controller is not None and live.controller.paused


@pytest.mark.parametrize(
    ("position", "written_in_pause", "closed"),
    [
        (30.0, None, False),
        (None, None, False),
        (30.0, 0.0, True),
        (0.0, None, True),
        (0.0, 0.0, True),
    ],
    ids=[
        "refused",
        "refused_without_position",
        "position_lags",
        "closed_by_device",
        "closed",
    ],
)
def test_only_a_refused_closure_is_taken_out_of_the_commands(
    monkeypatch, position: float | None, written_in_pause: float | None, closed: bool
) -> None:
    """After a pause the valve counts as closed unless it refused to close."""
    from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
        compute as compute_module,
    )

    clock = [1_700_000_000.0]
    monkeypatch.setattr(compute_module, "time", lambda: clock[0])
    trv = _make_trv("climate.x", current_temperature=19.0, supports_valve=True)
    bt = _make_bt(real_trvs={"climate.x": trv})
    first, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert first is not None and first.valve_percent > 0
    trv.last_valve_percent = float(first.valve_percent)
    clock[0] += 600.0
    bt.contact_open = True
    _compute_mpc_v2_balance(bt, "climate.x")
    paused_at = clock[0]
    if written_in_pause is not None:
        trv.last_valve_percent = written_in_pause
    trv.valve_position = position
    clock[0] += 600.0
    bt.contact_open = False

    _compute_mpc_v2_balance(bt, "climate.x")

    (live,) = bt.state_mgr._mpc_v2_live.values()
    assert live.controller is not None
    assert (paused_at in live.controller._u_times) is closed


def test_daqp_absence_uses_portable_solver(monkeypatch) -> None:
    """MPC v2 keeps dispatching through the portable solver without DAQP."""
    from custom_components.better_thermostat.utils.calibration.mpc_v2_internals import (
        qp_optimiser,
    )

    monkeypatch.setattr(qp_optimiser, "DAQP_AVAILABLE", False)
    monkeypatch.setattr(qp_optimiser, "_daqp", None)

    real_trvs = {
        "climate.x": _make_trv(
            "climate.x", current_temperature=19.0, supports_valve=True
        )
    }
    bt = _make_bt(real_trvs=real_trvs)

    out, supports = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is not None and supports is True
    assert real_trvs["climate.x"].calibration_balance is not None


def _capture_controller_input(monkeypatch) -> list[Any]:
    """Record every MpcV2Input the dispatcher hands to the controller."""
    from custom_components.better_thermostat import calibration

    seen: list[Any] = []
    real_compute = calibration.compute_mpc_v2

    def _recording_compute(inp, params, state=None, **kwargs):
        seen.append(inp)
        return real_compute(inp, params, state=state, **kwargs)

    monkeypatch.setattr(calibration, "compute_mpc_v2", _recording_compute)
    return seen


def test_setpoint_steered_trv_keeps_its_reported_opening_out_of_the_controller(
    monkeypatch,
) -> None:
    """A TRV BT steers through its setpoint must not feed its opening back as BT's command.

    The next plan starts from the applied input, so a reported opening the
    TRV chose itself would pull BT's next command towards it.
    """
    seen = _capture_controller_input(monkeypatch)
    trv = _make_trv("climate.x", current_temperature=19.0, supports_valve=False)
    trv.valve_position = 80.0
    bt = _make_bt(real_trvs={"climate.x": trv})

    _compute_mpc_v2_balance(bt, "climate.x")

    assert len(seen) == 1
    assert seen[0].applied_valve_percent is None


def test_direct_valve_trv_feeds_its_reported_opening_to_the_controller(
    monkeypatch,
) -> None:
    """A valve BT writes itself must reach the controller as the applied input."""
    seen = _capture_controller_input(monkeypatch)
    trv = _make_trv("climate.x", current_temperature=19.0, supports_valve=True)
    trv.valve_position = 80.0
    bt = _make_bt(real_trvs={"climate.x": trv})

    _compute_mpc_v2_balance(bt, "climate.x")

    assert len(seen) == 1
    assert seen[0].applied_valve_percent == 80.0


def test_a_late_position_report_does_not_revert_the_written_opening(
    monkeypatch,
) -> None:
    """A device that echoes its position late keeps getting the planned opening.

    The first cycle plans an opening and the adapter writes it. A minute later
    the device still reports its old, closed position; that report is the
    plant input the observer learns from, and the next plan starts from it,
    but until that plan the dispatcher keeps sending what was written instead
    of closing the valve again.
    """
    from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
        compute as compute_module,
    )

    clock = [1_700_000_000.0]
    monkeypatch.setattr(compute_module, "time", lambda: clock[0])
    trv = _make_trv("climate.x", current_temperature=19.0, supports_valve=True)
    trv.valve_position = 0.0
    trv.last_valve_percent = 0.0
    bt = _make_bt(real_trvs={"climate.x": trv})

    first, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert first is not None and first.valve_percent > 0
    trv.last_valve_percent = float(first.valve_percent)

    clock[0] += 60.0
    second, _ = _compute_mpc_v2_balance(bt, "climate.x")

    assert second is not None
    assert second.valve_percent == first.valve_percent


@pytest.mark.parametrize(
    ("mode", "from_trvs"),
    [(ControlMode.OPTIMAL, False), (ControlMode.SENSOR_FALLBACK, True)],
)
def test_the_controller_learns_whether_the_room_reading_is_the_trvs_substitute(
    monkeypatch, mode: ControlMode, from_trvs: bool
) -> None:
    """Under the sensor fallback the controller is told its reading comes from the TRVs."""
    seen = _capture_controller_input(monkeypatch)
    monkeypatch.setattr(
        "custom_components.better_thermostat.calibration.reachable_trv_temperature",
        lambda _bt, _entity_id: 19.0,
    )
    trv = _make_trv("climate.x", current_temperature=19.0, supports_valve=True)
    bt = _make_bt(real_trvs={"climate.x": trv})
    bt.kernel_state.control_mode.mode = mode

    _compute_mpc_v2_balance(bt, "climate.x")

    assert len(seen) == 1
    assert seen[0].room_temperature_from_trvs is from_trvs
    assert seen[0].room_temperature == (19.0 if from_trvs else bt.room_temperature)


def _reporting(bt: Any, *, unavailable: frozenset[str] = frozenset()) -> Any:
    """Let every TRV of ``bt`` report its reading, except the ``unavailable`` ones."""
    states = {
        entity_id: State(
            entity_id,
            STATE_UNAVAILABLE if entity_id in unavailable else "heat",
            {"current_temperature": trv.current_temperature},
        )
        for entity_id, trv in bt.real_trvs.items()
    }
    bt.hass = SimpleNamespace(
        states=SimpleNamespace(get=states.get),
        config=SimpleNamespace(
            units=SimpleNamespace(temperature_unit=UnitOfTemperature.CELSIUS)
        ),
    )
    return bt


def _split_group(**overrides: Trv) -> Any:
    """Return a group of a TRV at 19 °C and one at 21 °C with the split on.

    The room is a kelvin below its target, so the group command lies well
    inside the range and a boost of 16 percent for the colder TRV shows.
    """
    real_trvs = {
        "climate.living_cold": _make_trv(
            "climate.living_cold", current_temperature=19.0, supports_valve=True
        ),
        "climate.living_warm": _make_trv(
            "climate.living_warm", current_temperature=21.0, supports_valve=True
        ),
    }
    real_trvs.update(overrides)
    bt = _reporting(_make_bt(real_trvs=real_trvs))
    bt.distribute_valve_by_trv_temperature = True
    bt.heat_target_temperature = 20.5
    return bt


def _shares(bt: Any) -> dict[str, tuple[float, float]]:
    """Dispatch every TRV and return its (group command, share) pair."""
    shares = {}
    for entity_id, trv in bt.real_trvs.items():
        _compute_mpc_v2_balance(bt, entity_id)
        balance = _published_balance(trv)
        shares[entity_id] = (
            _debug_number(balance, "group_valve_pct"),
            _debug_number(balance, "distributed_valve_pct"),
        )
    return shares


def test_a_group_split_by_trv_temperature_opens_the_colder_trv_further() -> None:
    """The warmest TRV gets the group command, a colder one 8 percent per kelvin more."""
    shares = _shares(_split_group())

    group_cold, share_cold = shares["climate.living_cold"]
    group_warm, share_warm = shares["climate.living_warm"]
    assert 0.0 < group_cold < 84.0
    assert share_cold == pytest.approx(group_cold + 16.0)
    assert share_warm == group_warm


def test_a_colder_trv_is_still_held_to_its_own_cap() -> None:
    """The boost does not lift a TRV past its maximum opening."""
    capped = _make_trv(
        "climate.living_cold",
        current_temperature=19.0,
        supports_valve=True,
        valve_max_opening=10.0,
    )

    shares = _shares(_split_group(**{"climate.living_cold": capped}))

    assert shares["climate.living_cold"][1] == 10.0


def test_an_offset_calibrated_trv_takes_the_group_command() -> None:
    """Its reading carries the offset BT writes, so it is not compared by."""
    offset_calibrated = replace(
        _make_trv(
            "climate.living_cold", current_temperature=19.0, supports_valve=False
        ),
        calibration=CalibrationOutput.LOCAL_BASED,
    )

    shares = _shares(_split_group(**{"climate.living_cold": offset_calibrated}))

    for group, share in shares.values():
        assert share == group


def test_a_released_trv_is_no_reference() -> None:
    """A released warm TRV does not lift the colder controlled one."""
    bt = _split_group()
    bt.released_trvs = {"climate.living_warm"}

    _compute_mpc_v2_balance(bt, "climate.living_cold")
    balance = _published_balance(bt.real_trvs["climate.living_cold"])

    assert _debug_number(balance, "distributed_valve_pct") == _debug_number(
        balance, "group_valve_pct"
    )


def test_an_unavailable_trv_is_no_reference() -> None:
    """The last reading of a TRV that is gone does not lift the others."""
    bt = _split_group()
    _reporting(bt, unavailable=frozenset({"climate.living_warm"}))

    _compute_mpc_v2_balance(bt, "climate.living_cold")
    balance = _published_balance(bt.real_trvs["climate.living_cold"])

    assert _debug_number(balance, "distributed_valve_pct") == _debug_number(
        balance, "group_valve_pct"
    )


@pytest.mark.parametrize(("predictive", "horizon_steps"), [(False, 12), (True, 24)])
def test_only_a_room_planning_with_predicted_gains_takes_the_longer_horizon(
    predictive: bool, horizon_steps: int
) -> None:
    """The room that did not ask for the prediction keeps its one-hour plan."""
    trv = _make_trv("climate.single", current_temperature=19.0, supports_valve=True)
    trv.advanced["predictive_disturbance"] = predictive
    bt = _make_bt(real_trvs={"climate.single": trv})
    bt.heating_blocked_by = None
    bt.hourly_forecast = None
    bt.state_mgr.get_disturbance_profile = lambda key: DisturbanceProfile()
    bt.state_mgr.set_disturbance_profile = lambda key, profile: None

    _compute_mpc_v2_balance(bt, "climate.single")

    (state,) = bt.state_mgr._mpc_v2_live.values()
    assert state.controller is not None
    assert state.controller.optimiser.N == horizon_steps


def test_the_tracker_reads_the_coupling_as_a_rate_per_minute() -> None:
    """The plant's coupling is a ratio; the tracker's model wants 1/min."""
    trv = _make_trv("climate.single", current_temperature=19.0, supports_valve=True)
    bt = _make_bt(real_trvs={"climate.single": trv})
    record = MagicMock()
    bt.anomaly_evidence.record_mpc_v2_diagnostics = record

    _compute_mpc_v2_balance(bt, "climate.single")

    kwargs = record.call_args.kwargs
    (state,) = bt.state_mgr._mpc_v2_live.values()
    assert state.cycle_output is not None
    diagnostics = state.cycle_output.diagnostics
    assert kwargs["k_rad_room_per_min"] == pytest.approx(
        diagnostics.coupling_rad_room / diagnostics.tau_room_min
    )
    assert kwargs["k_loss_per_min"] == pytest.approx(1.0 / diagnostics.tau_room_min)
