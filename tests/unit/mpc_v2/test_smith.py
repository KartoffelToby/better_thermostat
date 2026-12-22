"""The Smith predictor and the controller's dead-time bookkeeping."""

from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Controller,
    MpcV2Input,
    MpcV2Params,
    compute_mpc_v2,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.plant import (
    PlantModelRC2,
    PlantParams,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.smith import (
    SmithPredictor,
)

_PLANT = PlantModelRC2(PlantParams(), dt_s=30.0)


def test_nothing_in_flight_leaves_the_state() -> None:
    x = np.array([20.0, 30.0])

    out = SmithPredictor(_PLANT).predict(x, [], 5.0)

    np.testing.assert_array_equal(out, x)
    assert out is not x


def test_each_command_in_flight_acts_for_its_own_duration() -> None:
    x0 = np.array([20.0, 30.0])

    out = SmithPredictor(_PLANT).predict(x0, [(45.0, 0.2), (75.0, 0.8)], 5.0, 0.01)

    expected = _PLANT.propagate(x0, 0.2, 5.0, 45.0, 0.01)
    expected = _PLANT.propagate(expected, 0.8, 5.0, 75.0, 0.01)
    np.testing.assert_allclose(out, expected, atol=1e-12)


def _controller(dead_time_s: float) -> MpcV2Controller:
    params = MpcV2Params()
    return MpcV2Controller(
        replace(params, plant=replace(params.plant, valve_command_delay_s=dead_time_s))
    )


def _sent(controller: MpcV2Controller, commands: list[tuple[float, float]]) -> None:
    for t_s, u in commands:
        controller._u_history.append(u)
        controller._u_times.append(t_s)


def test_the_commands_in_flight_span_the_window_exactly() -> None:
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.1), (288.0, 0.5), (576.0, 0.9)])

    assert controller._commands_between(400.0, 700.0) == [(176.0, 0.5), (124.0, 0.9)]


def test_before_the_oldest_command_the_valve_held_it() -> None:
    controller = _controller(300.0)
    _sent(controller, [(1000.0, 0.4)])

    assert controller._commands_between(900.0, 1100.0) == [(200.0, 0.4)]


def test_without_a_command_the_last_input_holds() -> None:
    controller = _controller(300.0)
    controller._last_u = 0.3

    assert controller._commands_between(0.0, 60.0) == [(60.0, 0.3)]
    assert controller._commands_between(60.0, 60.0) == []


def test_the_observer_sees_the_command_the_radiator_receives() -> None:
    """Over an interval the radiator receives the commands sent a dead time earlier."""
    controller = _controller(120.0)
    _sent(controller, [(0.0, 0.0), (300.0, 1.0)])

    assert controller._mean_input_at_radiator(360.0, 420.0, 120.0) == pytest.approx(0.0)
    assert controller._mean_input_at_radiator(390.0, 450.0, 120.0) == pytest.approx(0.5)
    assert controller._mean_input_at_radiator(420.0, 480.0, 120.0) == pytest.approx(1.0)


def test_a_restored_controller_keeps_the_command_times() -> None:
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.1), (330.0, 0.5)])
    controller._last_mpc_t_s = 330.0

    restored = _controller(300.0)
    restored.restore_snapshot(controller.export_snapshot())

    assert list(restored._u_times) == [0.0, 330.0]
    assert restored._commands_between(200.0, 400.0) == controller._commands_between(
        200.0, 400.0
    )


def test_a_snapshot_without_command_times_spaces_them_one_step_apart() -> None:
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.1), (330.0, 0.5)])
    controller._last_mpc_t_s = 330.0
    snapshot = replace(controller.export_snapshot(), u_times=[])

    restored = _controller(300.0)
    restored.restore_snapshot(snapshot)

    step_s = restored.params.qp.step_s
    assert list(restored._u_times) == [330.0 - step_s, 330.0]


@pytest.mark.parametrize("dead_time_s", [0.0, 120.0, 300.0, 1200.0])
def test_a_plan_predicts_the_dead_time_rounded_up_to_whole_steps(
    dead_time_s: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """The replay window is the dead time rounded up to whole QP steps."""
    controller = _controller(dead_time_s)
    windows: list[float] = []

    def predict(x_now, commands_in_flight, T_outdoor, disturbance_rate=0.0):
        windows.append(sum(duration for duration, _ in commands_in_flight))
        return x_now

    monkeypatch.setattr(controller.smith, "predict", predict)
    controller.step(t_s=1_000.0, T_room=20.0, T_target=21.0, T_outdoor=5.0)

    step_s = controller.plant_coarse.dt_s
    assert windows == [pytest.approx(-(-dead_time_s // step_s) * step_s)]


@pytest.mark.parametrize(("dead_time_s", "observed_u"), [(0.0, 0.8), (120.0, 0.25)])
def test_the_observer_steps_with_what_reaches_the_radiator(
    dead_time_s: float, observed_u: float, monkeypatch: pytest.MonkeyPatch
) -> None:
    """Under a dead time the observer steps with the delayed input, not the last command."""
    controller = _controller(dead_time_s)
    controller._last_u = 0.8
    monkeypatch.setattr(controller, "_mean_input_at_radiator", lambda *_: 0.25)
    inputs: list[float] = []
    update = controller.kalman.update

    def spy(T_room, u, *args, **kwargs):
        inputs.append(u)
        return update(T_room, u, *args, **kwargs)

    monkeypatch.setattr(controller.kalman, "update", spy)
    controller.step(t_s=1_000.0, T_room=20.0, T_target=21.0, T_outdoor=5.0)

    assert inputs == [pytest.approx(observed_u)]


def test_an_empty_interval_observes_the_last_command() -> None:
    controller = _controller(120.0)
    _sent(controller, [(0.0, 0.2)])
    controller._last_u = 0.6

    assert controller._mean_input_at_radiator(300.0, 300.0, 120.0) == 0.6


def test_a_clock_step_back_keeps_the_commands_in_flight_apart() -> None:
    """After the clock steps back, no command counts twice over the replay window."""
    controller = _controller(300.0)
    controller.step(t_s=1_000.0, T_room=20.0, T_target=21.0, T_outdoor=5.0)
    controller.step(t_s=1_300.0, T_room=20.1, T_target=21.0, T_outdoor=5.0)
    held_u = controller._last_u

    controller.step(t_s=0.0, T_room=20.2, T_target=21.0, T_outdoor=5.0)

    assert all(t_s <= 0.0 for t_s in controller._u_times)
    assert len(controller._u_times) == len(controller._u_history)
    segments = controller._commands_between(-288.0, 288.0)
    assert sum(duration for duration, _ in segments) == pytest.approx(576.0)
    assert segments[0] == (pytest.approx(288.0), pytest.approx(held_u))


def test_before_the_first_command_the_valve_held_the_previous_input() -> None:
    controller = _controller(300.0)
    held_u = controller._last_u

    controller.step(t_s=1_000.0, T_room=18.0, T_target=21.0, T_outdoor=5.0)

    assert controller._last_u != held_u
    assert controller._commands_between(700.0, 1_000.0) == [(300.0, held_u)]


def test_an_input_that_changes_between_plans_starts_at_its_cycle() -> None:
    controller = _controller(300.0)
    _sent(controller, [(1_000.0, 0.4)])
    controller._last_t_s = 1_060.0

    controller.set_command_u(0.2)

    assert controller._commands_between(1_000.0, 1_120.0) == [(60.0, 0.4), (60.0, 0.2)]


def test_an_input_on_the_cycle_of_its_command_replaces_it() -> None:
    controller = _controller(300.0)
    _sent(controller, [(1_000.0, 0.4)])
    controller._last_t_s = 1_000.0

    controller.set_command_u(0.35)

    assert list(controller._u_times) == [1_000.0]
    assert list(controller._u_history) == [0.35]


def test_an_unchanged_input_between_plans_adds_no_entry() -> None:
    controller = _controller(300.0)
    _sent(controller, [(1_000.0, 0.4)])
    controller._last_t_s = 1_060.0

    controller.set_command_u(0.4)

    assert list(controller._u_times) == [1_000.0]


@pytest.mark.parametrize("last_t_s", [1_000.0, 1_060.0])
def test_a_position_report_leaves_the_sent_commands(last_t_s: float) -> None:
    """A report that lags the valve does not overwrite a command in flight."""
    controller = _controller(300.0)
    _sent(controller, [(1_000.0, 0.5)])
    controller._last_t_s = last_t_s

    controller.set_applied_u(0.0)

    assert controller._last_u == 0.0
    assert list(controller._u_history) == [0.5]
    assert list(controller._u_times) == [1_000.0]


def test_a_pause_closes_the_valve_in_the_commands_sent() -> None:
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.3)])

    controller.mark_paused(600.0)
    controller.mark_paused(900.0)

    assert controller._commands_between(0.0, 1200.0) == [(600.0, 0.3), (600.0, 0.0)]


def test_a_pause_with_the_valve_already_closed_adds_no_command() -> None:
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.0)])

    controller.mark_paused(600.0)

    assert list(controller._u_history) == [0.0]


def test_the_radiator_cools_across_a_pause() -> None:
    """After a pause the observer starts from a radiator that cooled down."""
    params = MpcV2Params()
    params = replace(params, plant=replace(params.plant, valve_command_delay_s=300.0))
    state = None
    t_s = 1_000_000.0

    def cycle(room: float, *, window_open: bool, applied: float | None):
        nonlocal state, t_s
        out, state = compute_mpc_v2(
            MpcV2Input(
                key="k",
                target_temperature=21.0,
                room_temperature=room,
                trv_temperature=None,
                window_open=window_open,
                heating_allowed=True,
                outdoor_temperature=5.0,
                max_opening_percent=100.0,
                applied_valve_percent=applied,
            ),
            params,
            state=state,
            now=t_s,
        )
        t_s += 300.0
        return out

    applied = None
    for _ in range(60):
        out = cycle(21.0, window_open=False, applied=applied)
        assert out is not None
        applied = out.valve_percent
    assert out.diagnostics.T_rad_hat > 30.0
    for _ in range(24):
        cycle(19.0, window_open=True, applied=None)

    out = cycle(20.5, window_open=False, applied=None)

    assert out is not None
    assert out.diagnostics.T_rad_hat < 25.0


def test_the_first_plan_after_a_pause_starts_from_a_closed_valve() -> None:
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.3)])
    controller._last_u = 0.3

    controller.mark_paused(600.0)

    assert controller._last_u == 0.0


@pytest.mark.parametrize(
    ("applied", "expected"),
    [(0.3, [(1200.0, 0.3)]), (0.0, [(600.0, 0.3), (600.0, 0.0)])],
    ids=["still_open", "closed"],
)
def test_a_valve_found_open_after_a_pause_never_took_the_closure(
    applied: float, expected: list[tuple[float, float]]
) -> None:
    """A closure the valve refused leaves the command before it in force."""
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.3)])
    controller._last_t_s = 300.0
    controller.mark_paused(600.0)

    controller.set_applied_u(applied)

    assert controller._commands_between(0.0, 1200.0) == expected
    assert controller._last_u == applied


def test_a_late_position_report_keeps_the_command_in_flight() -> None:
    """Outside a pause a reported opening leaves the commands sent alone."""
    controller = _controller(300.0)
    _sent(controller, [(0.0, 0.3), (300.0, 0.0)])
    controller._last_t_s = 300.0

    controller.set_applied_u(0.3)

    assert list(controller._u_history) == [0.3, 0.0]
