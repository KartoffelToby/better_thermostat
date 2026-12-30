"""MPC v2 starts the valve motor only for a change worth it.

Every opening that differs from the last one is a radio message and a motor
start on a battery-powered TRV. The controller's plan is replaced by scripted
openings here, so each test states what the valve gets for a given plan.
"""

from __future__ import annotations

from typing import Any
from unittest.mock import patch

import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    MpcV2State,
    compute_mpc_v2,
    export_mpc_v2_state,
    import_mpc_v2_state,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.controller import (
    MpcV2Controller,
)

CYCLE_S = 300.0


class _Valve:
    """Feeds planned openings to ``compute_mpc_v2`` and collects what it sends."""

    def __init__(self) -> None:
        self.state = MpcV2State()
        self.now = 1_700_000_000.0

    def plan(
        self,
        percent: float,
        *,
        target: float = 21.0,
        cap: float = 100.0,
        window_open: bool = False,
        cycle_s: float = CYCLE_S,
    ) -> int | None:
        """Run one cycle and return what is sent.

        ``percent`` is what the controller plans if a plan is due.
        """
        step = MpcV2Controller.step

        def scripted(controller: MpcV2Controller, **kwargs: Any) -> Any:
            command, diagnostics = step(controller, **kwargs)
            return percent / 100.0 if controller.planned else command, diagnostics

        with patch.object(MpcV2Controller, "step", scripted):
            out, self.state = compute_mpc_v2(
                MpcV2Input(
                    key="threshold",
                    target_temperature=target,
                    room_temperature=20.8,
                    outdoor_temperature=5.0,
                    max_opening_percent=cap,
                    window_open=window_open,
                ),
                MpcV2Params(),
                self.state,
                now=self.now,
            )
        self.now += cycle_s
        return None if out is None else out.valve_percent


def test_noise_of_a_percent_or_two_does_not_start_the_motor() -> None:
    """A battery TRV must not spend a motor start on sensor noise."""
    valve = _Valve()

    sent = [valve.plan(p) for p in (30, 32, 29, 31, 28, 30, 32, 28) * 6]

    assert set(sent) == {30}


@pytest.mark.parametrize("percent", [27, 33])
def test_a_change_of_three_percent_moves_the_valve(percent: int) -> None:
    """The room gets a change that matters on the cycle that plans it."""
    valve = _Valve()
    valve.plan(30)

    assert valve.plan(percent) == percent


def test_the_threshold_counts_from_the_opening_last_sent() -> None:
    """A plan that creeps upwards reaches the valve before it is far off."""
    valve = _Valve()

    assert [valve.plan(p) for p in (30, 31, 32, 33, 34, 35, 36)] == [
        30, 30, 30, 33, 33, 33, 36,
    ]  # fmt: skip


def test_the_controller_plans_on_with_the_opening_the_valve_holds() -> None:
    """The model counts the heat the valve lets through, not the heat planned."""
    valve = _Valve()
    valve.plan(30)
    valve.plan(32)

    assert valve.state.controller is not None
    snapshot = valve.state.controller.export_snapshot()
    assert snapshot.last_command_u == pytest.approx(0.30)
    assert snapshot.u_history[-1] == pytest.approx(0.30)


def test_a_small_change_that_lasts_an_hour_moves_the_valve() -> None:
    """An opening that is slightly off must not leave the room drifting."""
    valve = _Valve()
    valve.plan(30)

    sent = [valve.plan(32) for _ in range(13)]

    assert sent == [30] * 12 + [32]


def test_cycles_between_two_plans_do_not_restart_the_hour() -> None:
    """A chatty room sensor must not keep a lasting change from the valve."""
    valve = _Valve()
    valve.plan(30)

    sent = [valve.plan(32, cycle_s=100.0) for _ in range(42)]

    assert sent[0] == 30
    assert sent[-1] == 32


def test_the_hour_starts_over_when_the_change_turns_around() -> None:
    """Noise around the right opening costs no motor start, however long it goes on."""
    valve = _Valve()
    valve.plan(30)

    sent = [valve.plan(p) for p in [32] * 10 + [29] + [32] * 10 + [30] + [32] * 10]

    assert set(sent) == {30}


def test_a_clock_set_back_does_not_freeze_the_opening() -> None:
    """A time sync must not hold a lasting change back for more than an hour."""
    valve = _Valve()
    valve.plan(30)
    valve.plan(32)
    valve.now -= 86400.0

    sent = [valve.plan(32) for _ in range(13)]

    assert sent[-1] == 32


@pytest.mark.parametrize(
    ("first", "percent", "cap"),
    [(2, 0, 100.0), (98, 100, 100.0), (48, 50, 50.0)],
    ids=["closed", "fully-open", "maximum-opening"],
)
def test_the_ends_of_the_range_are_reached(
    first: int, percent: int, cap: float
) -> None:
    """A valve that should be shut or fully open is not left a crack off it."""
    valve = _Valve()
    valve.plan(first, cap=cap)

    assert valve.plan(percent, cap=cap) == percent


def test_a_lowered_maximum_opening_applies_at_once() -> None:
    """The user's cap holds from the cycle that sets it, by a percent as well."""
    valve = _Valve()
    valve.plan(50)

    assert valve.plan(49, cap=49.0) == 49
    assert valve.plan(47, cap=48.0) == 47


def test_a_new_target_moves_the_valve_by_any_amount() -> None:
    """The user sees the thermostat answer a new setpoint."""
    valve = _Valve()
    valve.plan(30, target=21.0)

    assert valve.plan(31, target=21.2) == 31


def test_a_new_target_counts_until_a_plan_answers_it() -> None:
    """A setpoint changed between two plans is answered by the next plan."""
    valve = _Valve()
    valve.plan(30, target=21.0, cycle_s=100.0)

    sent = [valve.plan(31, target=21.2, cycle_s=100.0) for _ in range(3)]

    assert sent == [30, 30, 31]


def test_the_first_opening_after_a_pause_is_sent() -> None:
    """The pause closed the valve, so the opening before it no longer stands."""
    valve = _Valve()
    valve.plan(30)
    assert valve.plan(30, window_open=True) is None

    assert valve.plan(31) == 31


def test_the_first_opening_after_a_restart_is_sent() -> None:
    """The valve may have been moved while Home Assistant was down."""
    valve = _Valve()
    valve.plan(30)
    stored = export_mpc_v2_state(valve.state)
    assert stored is not None
    valve.state = import_mpc_v2_state(stored, MpcV2Params())

    assert valve.plan(31) == 31
