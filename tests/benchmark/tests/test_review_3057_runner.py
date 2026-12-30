"""The runner at its edges: unusable steps, the clock over the day of holding, mixed commands, repeated names."""

from __future__ import annotations

from collections.abc import Sequence
import contextlib
from dataclasses import replace
import io
from typing import Any

import pytest

from tests.benchmark import runner
from tests.benchmark.actuator import Actuator
from tests.benchmark.adapters.base import (
    BenchmarkContext,
    BenchmarkOutput,
    ControllerFamily,
)
from tests.benchmark.adapters.baselines import LinearPAdapter
from tests.benchmark.metrics import MetricValues
from tests.benchmark.plant import PROFILE_MEASURED_P50
from tests.benchmark.reporter import ScenarioResult
from tests.benchmark.runner import _drive_adapter, main, run_from_holding, run_scenario
from tests.benchmark.scenarios import S01_SETPOINT_STEP_SMALL

_FIVE_MINUTES = replace(S01_SETPOINT_STEP_SMALL, duration_minutes=5)

_METRICS = MetricValues(
    max_overshoot_K=0.2,
    max_undershoot_K=0.1,
    settling_time_min=10.0,
    steady_state_error_K=0.05,
    rmse_tracking_K=0.1,
    valve_cycle_count=10,
    integral_valve_percent_minutes=100.0,
    delivered_heat_K=0.1,
    heat_per_kelvin_K=0.1,
    total_valve_travel_percent=500.0,
    motor_start_count=0.0,
    motor_starts_per_day=0.0,
    radio_write_count=0.0,
    radio_writes_per_day=0.0,
    run_duration_h=3.0,
    time_above_setpoint_K_h=0.1,
    time_below_setpoint_K_h=0.1,
    discomfort_K_h=0.0,
    transient_duration_h=2.0,
    valve_sweet_spot_residency_percent=50.0,
    settling_scored=True,
    settling_window_min=24.0 * 60.0,
    settling_error_K_h=0.0,
    held_offset_K=0.0,
)


class _StillRoom:
    """A plant that takes any command, shared or per TRV, and stays at 20 °C."""

    T_room = 20.0
    T_rad = 20.0
    heat_to_room_K_per_min = 0.0
    actuators: tuple[Actuator, ...] = ()

    def apply(
        self,
        dt_s: float,
        valve_percent: float,
        T_outdoor: float,
        Q_K_per_min: float,
        flow_temperature: float | None,
        heat_delivered: bool,
        valve_percent_per_trv: Sequence[float] | None = None,
    ) -> None:
        """Take the command and stay where the room is."""


class _ScriptedAdapter:
    """Returns its outputs in turn, the last one from then on, and records its clock."""

    name: str = "scripted"
    family: ControllerFamily = "valve"

    def __init__(self, *outputs: BenchmarkOutput) -> None:
        self._outputs = outputs
        self.times: list[float] = []

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        _ = prior

    def step(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        self.times.append(ctx.t)
        return self._outputs[min(len(self.times), len(self._outputs)) - 1]

    def export_state(self) -> dict[str, Any]:
        return {}


_SHARED = BenchmarkOutput(valve_percent=20.0)
_INDIVIDUAL = BenchmarkOutput(
    valve_percent=20.0, valve_percent_per_trv=(10.0, 20.0, 30.0)
)


def _run(argv: list[str]) -> tuple[int, str]:
    """Run ``main`` in one process on the gate's rooms, without a cache."""
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = main([*argv, "--rooms", "gate", "--jobs", "1", "--no-cache"])
    return rc, out.getvalue() + err.getvalue()


@pytest.mark.parametrize("step", ["nan", "inf", "1e-320"])
def test_main_rejects_a_step_no_day_of_holding_divides_by(step: str) -> None:
    """A step that is no finite, representable part of the day is a usage error."""
    rc, out = _run(["--controller", "linear_p", "--step-s", step])
    assert rc == 2
    assert "--step-s must" in out


def test_run_scenario_rejects_a_step_that_is_no_number() -> None:
    """A run names the step it cannot use."""
    with pytest.raises(ValueError, match="step_s"):
        run_scenario(LinearPAdapter(), S01_SETPOINT_STEP_SMALL, step_s=float("nan"))


def test_the_scored_run_follows_the_day_of_holding_by_one_step() -> None:
    """The controller is called once per step, over the end of its day of holding too."""
    step_s = 30.00000001
    adapter = _ScriptedAdapter(_SHARED)

    run_from_holding(
        adapter,
        _FIVE_MINUTES,
        lambda scenario: (_StillRoom(), 20.0),
        nominal_flow_temperature=55.0,
        losses=PROFILE_MEASURED_P50,
        step_s=step_s,
    )

    held = [t for t in adapter.times if t < runner.HOLDING_DAY_S - 1.0]
    gaps = [later - earlier for earlier, later in zip(adapter.times, adapter.times[1:])]
    assert len(held) == 2880
    assert max(gaps) == pytest.approx(step_s)


def test_a_shared_command_among_individual_ones_is_recorded_per_valve() -> None:
    """A group that got individual commands at any step records every step per valve."""
    adapter = _ScriptedAdapter(_SHARED, _INDIVIDUAL, _SHARED)
    series = _drive_adapter(
        adapter,
        _StillRoom(),
        _FIVE_MINUTES,
        30.0,
        60.0,
        handle_controller_restart=False,
    )
    assert [tuple(row) for row in series.valve_percent_per_trv] == [
        (20.0, 20.0, 20.0),
        (10.0, 20.0, 30.0),
        (20.0, 20.0, 20.0),
    ]


def test_a_run_of_shared_commands_records_no_row_per_valve() -> None:
    """A run in which the TRVs got one command leaves the per-TRV column empty."""
    series = _drive_adapter(
        _ScriptedAdapter(_SHARED),
        _StillRoom(),
        _FIVE_MINUTES,
        30.0,
        60.0,
        handle_controller_restart=False,
    )
    assert len(series.valve_percent_per_trv) == 0


def test_a_scenario_named_twice_counts_once(monkeypatch: pytest.MonkeyPatch) -> None:
    """A repeated scenario name adds no evidence, so it adds no column to the headline."""
    monkeypatch.setattr(
        runner,
        "_run_cell",
        lambda cell: ScenarioResult(cell.controller, cell.scenario, _METRICS),
    )
    rc, out = _run(
        [
            "--controller",
            "linear_p",
            "--scenario",
            "S09_window_open_short",
            "--scenario",
            "S01_setpoint_step_small",
            "--scenario",
            "S09_window_open_short",
        ]
    )
    assert rc == 0
    assert "5 rooms × 2 scenarios" in out
