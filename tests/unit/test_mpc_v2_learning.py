"""Tests for the MPC v2 learning decisions: sampling, fit claims, prior choice."""

from __future__ import annotations

from collections.abc import Callable
import math
from typing import Any

import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    PLANT_PRESETS,
    ReidFit,
    ReidOutcome,
    ReidSample,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.prior import (
    resolve_mpc_v2_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
    REID_FIT_INTERVAL_SECONDS,
    REID_FLOW_TOLERANCE_KELVIN,
    REID_MIN_SAMPLES,
    MpcV2ReidData,
    MpcV2ReidRuntime,
    build_reid_sample,
    claim_reid_fit,
    reid_fits_flow,
    reid_result_from_outcome,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    DEFAULT_FLOW_TEMPERATURE,
    MpcV2PlantPreset,
)
from custom_components.better_thermostat.utils.state_manager import (
    MpcV2ReidData as StateManagerReidData,
    MpcV2ReidRuntime as StateManagerReidRuntime,
)

_NOW = 1_000_000.0


def _sample(
    *,
    applied_valve_percent: float | None = 40.0,
    trv_temperature: float | None = 21.0,
    contact_open: bool = False,
    learning_held: bool = False,
    sensor_optimal: bool = True,
    last_sample: ReidSample | None = None,
) -> ReidSample | None:
    """Return what a cycle at ``_NOW`` in a 20.5 °C room with 5 °C outside records."""
    return build_reid_sample(
        room_temperature=20.5,
        applied_valve_percent=applied_valve_percent,
        trv_temperature=trv_temperature,
        outdoor_temperature=5.0,
        learning_held=learning_held,
        last_sample=last_sample,
        read_time_seconds=lambda: _NOW,
        read_sensor_optimal=lambda: sensor_optimal,
        read_contact_open=lambda: contact_open,
    )


def _sample_reads(
    *,
    applied_valve_percent: float | None = 40.0,
    learning_held: bool = False,
    sensor_optimal: bool = True,
    last_sample: ReidSample | None = None,
) -> list[str]:
    """Return which readers one cycle calls, in call order."""
    reads: list[str] = []

    def read(name: str, value: float | bool) -> Callable[[], Any]:
        def reader() -> float | bool:
            reads.append(name)
            return value

        return reader

    build_reid_sample(
        room_temperature=20.5,
        applied_valve_percent=applied_valve_percent,
        trv_temperature=21.0,
        outdoor_temperature=5.0,
        learning_held=learning_held,
        last_sample=last_sample,
        read_time_seconds=read("time", _NOW),
        read_sensor_optimal=read("rung", sensor_optimal),
        read_contact_open=read("contact", False),
    )
    return reads


def test_the_state_manager_still_exports_the_reid_records() -> None:
    assert StateManagerReidData is MpcV2ReidData
    assert StateManagerReidRuntime is MpcV2ReidRuntime


# -- Sampling ------------------------------------------------------------------


def test_an_optimal_cycle_records_the_confirmed_valve_input() -> None:
    assert _sample() == ReidSample(
        t_s=_NOW, T_room=20.5, u_frac=0.4, T_outdoor=5.0, T_trv=21.0, window_open=False
    )


def test_a_degraded_cycle_records_nothing() -> None:
    """Only the OPTIMAL rung pairs a live room reading with the valve input."""
    assert _sample(sensor_optimal=False) is None


def test_a_cycle_without_a_confirmed_valve_input_records_nothing() -> None:
    assert _sample(applied_valve_percent=None) is None


@pytest.mark.parametrize("valve_percent", [math.nan, math.inf, -math.inf])
def test_a_non_finite_valve_input_records_nothing(valve_percent: float) -> None:
    assert _sample(applied_valve_percent=valve_percent) is None


@pytest.mark.parametrize(("valve_percent", "fraction"), [(-5.0, 0.0), (150.0, 1.0)])
def test_the_valve_fraction_is_held_to_the_unit_interval(
    valve_percent: float, fraction: float
) -> None:
    sample = _sample(applied_valve_percent=valve_percent)
    assert sample is not None
    assert sample.u_frac == fraction


def test_an_open_contact_is_flagged_on_the_sample() -> None:
    sample = _sample(contact_open=True)
    assert sample is not None
    assert sample.window_open is True


def test_a_missing_trv_reading_is_recorded_as_none() -> None:
    sample = _sample(trv_temperature=None)
    assert sample is not None
    assert sample.T_trv is None


def test_a_held_cycle_records_one_paused_marker() -> None:
    """The first held cycle cuts the buffer, on any rung and without a valve input."""
    marker = _sample(
        learning_held=True, sensor_optimal=False, applied_valve_percent=None
    )
    assert marker == ReidSample(t_s=_NOW, T_room=20.5, u_frac=0.0, learning_paused=True)


def test_a_held_cycle_after_a_marker_records_nothing() -> None:
    """A long pause does not push real samples out of the bounded buffer."""
    marker = ReidSample(t_s=0.0, T_room=20.0, u_frac=0.0, learning_paused=True)
    assert _sample(learning_held=True, last_sample=marker) is None


def test_a_held_cycle_after_a_real_sample_records_a_marker() -> None:
    real = ReidSample(t_s=0.0, T_room=20.0, u_frac=0.3)
    marker = _sample(learning_held=True, last_sample=real)
    assert marker is not None
    assert marker.learning_paused is True


@pytest.mark.parametrize(
    ("cycle", "reads"),
    [
        ({}, ["rung", "time", "contact"]),
        ({"sensor_optimal": False}, ["rung"]),
        ({"applied_valve_percent": None}, ["rung"]),
        ({"applied_valve_percent": math.nan}, ["rung"]),
        ({"learning_held": True}, ["time"]),
        (
            {
                "learning_held": True,
                "last_sample": ReidSample(
                    t_s=0.0, T_room=20.0, u_frac=0.0, learning_paused=True
                ),
            },
            [],
        ),
    ],
    ids=["sample", "degraded", "no-valve", "non-finite", "marker", "held"],
)
def test_a_cycle_reads_only_what_its_outcome_needs(
    cycle: dict[str, Any], reads: list[str]
) -> None:
    """A cycle that records nothing reads neither the clock nor the contact."""
    assert _sample_reads(**cycle) == reads


# -- Fit claims ----------------------------------------------------------------


def _runtime(samples: int, *, last_attempt: float = 0.0) -> MpcV2ReidRuntime:
    """Return a runtime whose buffer holds ``samples`` spaced samples."""
    runtime = MpcV2ReidRuntime(last_fit_attempt_ts=last_attempt)
    for index in range(samples):
        runtime.buffer.append(
            ReidSample(t_s=float(index * 300), T_room=20.0, u_frac=0.5)
        )
    return runtime


def test_a_fit_is_claimed_once_the_buffer_holds_enough_samples() -> None:
    runtime = _runtime(REID_MIN_SAMPLES)

    samples = claim_reid_fit(runtime, now_seconds=_NOW, learning_held=False)

    assert samples == runtime.buffer.samples
    assert samples is not runtime.buffer.samples
    assert runtime.fit_inflight is True
    assert runtime.last_fit_attempt_ts == _NOW


def test_a_fit_is_not_claimed_one_sample_short() -> None:
    runtime = _runtime(REID_MIN_SAMPLES - 1)

    assert claim_reid_fit(runtime, now_seconds=_NOW, learning_held=False) is None
    assert runtime.fit_inflight is False
    assert runtime.last_fit_attempt_ts == 0.0


def test_a_fit_is_claimed_again_after_the_interval() -> None:
    runtime = _runtime(REID_MIN_SAMPLES, last_attempt=_NOW - REID_FIT_INTERVAL_SECONDS)
    assert claim_reid_fit(runtime, now_seconds=_NOW, learning_held=False) is not None


def test_a_fit_is_not_claimed_within_the_interval() -> None:
    last_attempt = _NOW - REID_FIT_INTERVAL_SECONDS + 1.0
    runtime = _runtime(REID_MIN_SAMPLES, last_attempt=last_attempt)

    assert claim_reid_fit(runtime, now_seconds=_NOW, learning_held=False) is None
    assert runtime.last_fit_attempt_ts == last_attempt


def test_the_interval_is_six_hours_and_the_minimum_240_samples() -> None:
    assert REID_FIT_INTERVAL_SECONDS == 6 * 3600.0
    assert REID_MIN_SAMPLES == 240


def test_a_fit_is_not_claimed_while_one_is_in_flight() -> None:
    runtime = _runtime(REID_MIN_SAMPLES)
    runtime.fit_inflight = True

    assert claim_reid_fit(runtime, now_seconds=_NOW, learning_held=False) is None
    assert runtime.last_fit_attempt_ts == 0.0


def test_a_fit_is_not_claimed_while_learning_is_held() -> None:
    runtime = _runtime(REID_MIN_SAMPLES)

    assert claim_reid_fit(runtime, now_seconds=_NOW, learning_held=True) is None
    assert runtime.fit_inflight is False
    assert runtime.last_fit_attempt_ts == 0.0


# -- Fit results ---------------------------------------------------------------

_FIT = ReidFit(tau_room_min=240.0, gain_heater=3.0, rmse_prior_K=0.4, rmse_fit_K=0.1)


def test_an_accepted_fit_becomes_a_stored_result() -> None:
    outcome = ReidOutcome(status="accepted", n_segments=4, n_samples=300, fit=_FIT)

    result = reid_result_from_outcome(
        outcome, fitted_at_seconds=1234.0, flow_temperature=40.0
    )

    assert result == MpcV2ReidData(
        tau_room_minutes=240.0,
        gain_heater=3.0,
        fitted_ts=1234.0,
        rmse_prior_kelvin=0.4,
        rmse_fit_kelvin=0.1,
        n_segments=4,
        flow_temperature=40.0,
    )


@pytest.mark.parametrize(
    "outcome",
    [
        ReidOutcome(status="rejected", n_segments=4, n_samples=300, fit=_FIT),
        ReidOutcome(status="insufficient_data", n_segments=1, n_samples=30),
    ],
)
def test_an_unaccepted_fit_stores_nothing(outcome: ReidOutcome) -> None:
    assert (
        reid_result_from_outcome(outcome, fitted_at_seconds=0.0, flow_temperature=65.0)
        is None
    )


@pytest.mark.parametrize(
    ("stored_flow", "fits"),
    [
        (65.0, True),
        (65.0 + REID_FLOW_TOLERANCE_KELVIN / 2, True),
        (65.0 - REID_FLOW_TOLERANCE_KELVIN / 2, True),
        (65.1, False),
        (64.9, False),
        (40.0, False),
    ],
)
def test_a_result_applies_only_under_its_own_flow_temperature(
    stored_flow: float, fits: bool
) -> None:
    data = MpcV2ReidData(flow_temperature=stored_flow)
    assert reid_fits_flow(data, 65.0) is fits


def test_the_flow_tolerance_excludes_its_own_bound() -> None:
    data = MpcV2ReidData(flow_temperature=REID_FLOW_TOLERANCE_KELVIN)
    assert reid_fits_flow(data, 0.0) is False
    assert REID_FLOW_TOLERANCE_KELVIN == 0.05


# -- Prior resolution ----------------------------------------------------------

_RESULT = MpcV2ReidData(tau_room_minutes=240.0, gain_heater=3.0)


def test_a_reid_result_wins_under_auto() -> None:
    plant = resolve_mpc_v2_plant_prior(
        MpcV2PlantPreset.AUTO, _RESULT, heating_power=0.04, heat_loss_rate=0.02
    )

    assert (plant.tau_room_min, plant.gain_heater) == (240.0, 3.0)
    assert plant.T_water == DEFAULT_FLOW_TEMPERATURE


def test_auto_without_a_result_derives_the_prior_from_heat_loss() -> None:
    plant = resolve_mpc_v2_plant_prior(
        MpcV2PlantPreset.AUTO, None, heating_power=0.04, heat_loss_rate=0.02
    )

    assert plant == make_plant_prior(heating_power=0.04, heat_loss_rate=0.02)
    assert plant.tau_room_min == 750.0


@pytest.mark.parametrize("preset", list(PLANT_PRESETS))
@pytest.mark.parametrize("result", [None, _RESULT])
def test_an_explicit_preset_beats_a_reid_result(
    preset: MpcV2PlantPreset, result: MpcV2ReidData | None
) -> None:
    plant = resolve_mpc_v2_plant_prior(
        preset, result, heating_power=0.04, heat_loss_rate=0.02
    )

    assert plant == PLANT_PRESETS[preset]
    assert plant is not PLANT_PRESETS[preset]
