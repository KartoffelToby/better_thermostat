"""Smoke tests for every controller adapter.

These verify that each adapter:
  - constructs cleanly with default params
  - returns a sensible BenchmarkOutput on first step
  - resets state without throwing
  - exports state as a dict
"""

from __future__ import annotations

from dataclasses import replace

import pytest

from tests.benchmark.adapters.base import BenchmarkContext, BenchmarkOutput
from tests.benchmark.adapters.baselines import (
    BangBangAdapter,
    LinearPAdapter,
    SteadyStateOracleAdapter,
)
from tests.benchmark.adapters.heating_power_adapter import HeatingPowerAdapter
from tests.benchmark.adapters.mpc_adapter import MpcAdapter
from tests.benchmark.adapters.mpc_v2_production_adapter import MpcV2ProductionAdapter
from tests.benchmark.adapters.passive_modes import (
    AggressiveCalibrationAdapter,
    DefaultCalibrationAdapter,
    NoCalibrationAdapter,
)
from tests.benchmark.adapters.pid_adapter import PidAdapter
from tests.benchmark.adapters.tpi_adapter import TpiAdapter
from tests.benchmark.sensor import SensorParams

_ADAPTERS = [
    pytest.param(MpcAdapter, id="mpc"),
    pytest.param(MpcV2ProductionAdapter, id="mpc_v2"),
    pytest.param(TpiAdapter, id="tpi"),
    pytest.param(PidAdapter, id="pid"),
    pytest.param(HeatingPowerAdapter, id="heating_power"),
    pytest.param(DefaultCalibrationAdapter, id="default"),
    pytest.param(AggressiveCalibrationAdapter, id="aggressive"),
    pytest.param(NoCalibrationAdapter, id="no_calibration"),
    pytest.param(BangBangAdapter, id="bangbang"),
    pytest.param(LinearPAdapter, id="linear_p"),
    pytest.param(SteadyStateOracleAdapter, id="steady_state_oracle"),
]


def _ctx(target: float = 21.0, current: float = 20.0) -> BenchmarkContext:
    return BenchmarkContext(
        t=0.0,
        dt=30.0,
        target_temperature=target,
        room_temperature=current,
        raw_room_temperature=current,
        trv_temperature=current,
        outdoor_temperature=5.0,
    )


@pytest.mark.parametrize("adapter_cls", _ADAPTERS)
def test_adapter_constructs_with_defaults(adapter_cls):
    """Every adapter constructs cleanly with no arguments."""
    adapter = adapter_cls()
    assert adapter.name
    assert adapter.family in ("valve", "offset", "duty")


@pytest.mark.parametrize("adapter_cls", _ADAPTERS)
def test_adapter_step_returns_output(adapter_cls):
    """Calling step() succeeds and yields a BenchmarkOutput.

    The one-populated-field contract itself is enforced (and separately
    tested) in ``BenchmarkOutput.__post_init__``; this test pins that
    every adapter's happy path gets through it without raising.
    """
    adapter = adapter_cls()
    out = adapter.step(_ctx())
    assert isinstance(out, BenchmarkOutput)


@pytest.mark.parametrize("adapter_cls", _ADAPTERS)
def test_adapter_reset_does_not_throw(adapter_cls):
    """reset() must not raise even when called repeatedly."""
    adapter = adapter_cls()
    adapter.reset()
    adapter.reset()
    adapter.reset()


@pytest.mark.parametrize("adapter_cls", _ADAPTERS)
def test_adapter_export_state_is_dict(adapter_cls):
    """export_state() returns a dict (possibly empty)."""
    adapter = adapter_cls()
    adapter.step(_ctx())
    snapshot = adapter.export_state()
    assert isinstance(snapshot, dict)


def test_error_drives_demand_for_feedback_controllers():
    """When current < setpoint, a P-controller and bang-bang command non-zero output."""
    for adapter_cls in (LinearPAdapter, BangBangAdapter):
        adapter = adapter_cls()
        out = adapter.step(_ctx(target=22.0, current=18.0))
        valve = out.valve_percent or 0.0
        assert valve > 0.0, f"{adapter_cls.__name__} should command heat when cold"


def test_benchmark_output_requires_exactly_one_family_field():
    """The output contract rejects empty and mixed-family outputs."""
    with pytest.raises(ValueError):
        BenchmarkOutput()
    with pytest.raises(ValueError):
        BenchmarkOutput(valve_percent=50.0, setpoint_offset_K=1.0)
    # The documented duty controllers' pairing stays allowed.
    out = BenchmarkOutput(duty_cycle_percent=40.0, valve_percent=40.0)
    assert out.duty_cycle_percent == 40.0


def test_state_backed_adapters_use_unique_default_keys():
    """Two default-keyed instances must not share controller state entries."""
    for cls in (PidAdapter, TpiAdapter, MpcAdapter):
        a, b = cls(), cls()
        assert a._key != b._key
    assert MpcV2ProductionAdapter()._unique_id != MpcV2ProductionAdapter()._unique_id
    assert PidAdapter(key="shared")._key == "shared"


def test_steady_state_oracle_feedback_uses_plant_truth():
    """The oracle's P-term reads the plant truth, not the lagged sensor."""
    adapter = SteadyStateOracleAdapter()
    ctx = BenchmarkContext(
        t=0.0,
        dt=30.0,
        target_temperature=21.0,
        room_temperature=18.0,  # lagged/noisy sensor reading
        raw_room_temperature=21.0,  # plant truth already at setpoint
        trv_temperature=None,
        outdoor_temperature=5.0,
    )
    out = adapter.step(ctx)
    assert out.diagnostics["error_K"] == pytest.approx(0.0)


def test_steady_state_oracle_feedback_includes_the_sensor_calibration_error():
    """The oracle sees a sensor bias as every other controller does."""
    adapter = SteadyStateOracleAdapter()
    ctx = BenchmarkContext(
        t=0.0,
        dt=30.0,
        target_temperature=21.0,
        room_temperature=21.0,
        raw_room_temperature=20.5,
        trv_temperature=None,
        outdoor_temperature=5.0,
        sensor_calibration_error_K=0.5,
    )
    out = adapter.step(ctx)
    assert out.diagnostics["error_K"] == pytest.approx(0.0)


def test_benchmark_output_rejects_mismatched_duty_valve_mirror():
    """duty_cycle_percent paired with a non-matching valve_percent is rejected."""
    BenchmarkOutput(valve_percent=30.0, duty_cycle_percent=30.0)  # mirror OK
    with pytest.raises(ValueError):
        BenchmarkOutput(valve_percent=50.0, duty_cycle_percent=30.0)


def test_benchmark_output_checks_the_per_trv_commands():
    """Per-TRV commands come alone with a valve output that is their mean."""
    BenchmarkOutput(valve_percent=30.0, valve_percent_per_trv=(20.0, 40.0))
    with pytest.raises(ValueError, match="empty"):
        BenchmarkOutput(valve_percent=0.0, valve_percent_per_trv=())
    with pytest.raises(ValueError, match="mean"):
        BenchmarkOutput(valve_percent=25.0, valve_percent_per_trv=(20.0, 40.0))
    with pytest.raises(ValueError, match="valve output alone"):
        BenchmarkOutput(setpoint_offset_K=1.0, valve_percent_per_trv=(20.0,))


def _ctx_at(t: float, target: float = 21.0, current: float = 20.0) -> BenchmarkContext:
    return BenchmarkContext(
        t=t,
        dt=30.0,
        target_temperature=target,
        room_temperature=current,
        raw_room_temperature=current,
        trv_temperature=current,
        outdoor_temperature=5.0,
    )


def test_mpc_adapter_partitions_state_by_target_bucket():
    """A setpoint move across a 0.5 K boundary allocates a new bucket state.

    Mirrors production's ``build_mpc_key`` partitioning: one state per
    0.5-K-rounded target, all buckets visible to ``compute_mpc`` for
    sibling seeding.
    """
    adapter = MpcAdapter()
    adapter.step(_ctx_at(0.0, target=21.0))
    adapter.step(_ctx_at(30.0, target=22.3))  # rounds to bucket t22.5
    keys = sorted(adapter._all_states)
    assert len(keys) == 2
    assert keys[0].endswith(":t21.0")
    assert keys[1].endswith(":t22.5")


def test_mpc_adapter_rehydrates_bucket_states_from_prior():
    """reset(prior=export_state()) restores the per-bucket state map."""
    adapter = MpcAdapter()
    for i in range(5):
        adapter.step(_ctx_at(i * 30.0))
    snapshot = adapter.export_state()
    assert snapshot  # at least one bucket learned
    adapter.reset(prior=snapshot)
    assert set(adapter._all_states) == set(snapshot)
    adapter.reset()
    assert adapter._all_states == {}


def test_pid_adapter_rehydrates_from_prior():
    """reset(prior=export_state()) restores PID internals."""
    adapter = PidAdapter()
    for i in range(5):
        adapter.step(_ctx_at(i * 30.0))
    snapshot = adapter.export_state()
    integral = adapter._state.pid_integral
    last_percent = adapter._state.last_percent
    adapter.reset(prior=snapshot)
    assert adapter._state.pid_integral == integral
    assert adapter._state.last_percent == last_percent


def test_tpi_adapter_rehydrates_from_prior():
    """reset(prior=export_state()) restores TPI internals."""
    adapter = TpiAdapter()
    for i in range(5):
        adapter.step(_ctx_at(i * 30.0))
    snapshot = adapter.export_state()
    last_percent = adapter._state.last_percent
    adapter.reset(prior=snapshot)
    assert adapter._state.last_percent == last_percent


def test_mpc_v2_adapter_rehydrates_from_prior():
    """reset(prior=export_state()) restores the MPC v2 controller."""
    adapter = MpcV2ProductionAdapter()
    for i in range(5):
        adapter.step(_ctx_at(i * 30.0))
    snapshot = adapter.export_state()
    key = adapter._state_key(21.0)
    last_percent = adapter._live[key].last_percent
    adapter.reset(prior=snapshot)
    adapter.step(_ctx_at(150.0))
    assert adapter.controller_for(21.0) is not None
    assert adapter._live[key].last_compute_ts == 150.0
    assert adapter._stored[key].last_percent == last_percent


def test_mpc_v2_adapter_reports_the_previous_plant_valve_as_applied():
    """The valve the plant received last step reaches the controller as applied."""
    adapter = MpcV2ProductionAdapter()
    adapter.step(_ctx_at(0.0))
    controller = adapter.controller_for(21.0)
    assert controller is not None
    applied: list[float] = []
    original = controller.set_applied_u

    def _record(u: float) -> None:
        applied.append(u)
        original(u)

    controller.set_applied_u = _record
    ctx = _ctx_at(30.0)
    adapter.step(replace(ctx, last_valve_percent=73.0))
    assert applied == [pytest.approx(0.73)]


def test_mpc_v2_adapter_closes_the_valve_while_the_window_is_open():
    """An early exit maps to a closed valve, not to the previous command."""
    adapter = MpcV2ProductionAdapter()
    ctx = _ctx_at(0.0, target=22.0, current=18.0)
    out = adapter.step(replace(ctx, window_open=True, last_valve_percent=60.0))
    assert out.valve_percent == 0.0


@pytest.mark.parametrize(
    ("report_threshold_K", "resolution_K", "learned_K"),
    [
        pytest.param(0.5, 0.1, 0.5, id="threshold"),
        pytest.param(0.0, 0.3, 0.3, id="every-change-at-resolution"),
        pytest.param(0.4, 0.3, 0.6, id="threshold-between-resolution-steps"),
        pytest.param(0.27, 0.09, 0.27, id="threshold-on-a-resolution-step"),
        pytest.param(0.4, 0.0, 0.4, id="unrounded"),
    ],
)
def test_mpc_v2_adapter_adopts_the_sensor_threshold_and_keeps_it(
    report_threshold_K: float, resolution_K: float, learned_K: float
) -> None:
    """The report band starts learned and survives the first control step."""
    adapter = MpcV2ProductionAdapter()
    adapter.adopt_sensor(
        SensorParams(report_threshold_K=report_threshold_K, resolution_K=resolution_K)
    )
    adapter.step(_ctx_at(0.0))
    adapter.step(_ctx_at(300.0))
    controller = adapter.controller_for(21.0)
    assert controller is not None
    assert controller.report_band.threshold_K == pytest.approx(learned_K)


def test_mpc_v2_adapter_seeds_the_sensor_threshold_after_an_open_window_start():
    """A bucket first seen with the window open gets its band once it is built."""
    adapter = MpcV2ProductionAdapter()
    adapter.adopt_sensor(SensorParams(report_threshold_K=0.5, resolution_K=0.1))

    adapter.step(replace(_ctx_at(0.0), window_open=True))
    assert adapter.controller_for(21.0) is None
    adapter.step(_ctx_at(300.0))

    controller = adapter.controller_for(21.0)
    assert controller is not None
    assert controller.report_band.threshold_K == pytest.approx(0.5)
