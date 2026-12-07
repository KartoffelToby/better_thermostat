"""Tests for the oscillation margin in tests/benchmark/stability.py."""

from __future__ import annotations

from collections.abc import Callable
import contextlib
import io
import math

import pytest

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    make_plant_prior,
)
from tests.benchmark import stability
from tests.benchmark.adapters.mpc_v2_adapter import MpcV2Adapter
from tests.benchmark.adapters.tpi_adapter import TpiAdapter
from tests.benchmark.metrics import TimeSeries
from tests.benchmark.stability import (
    LateWindow,
    MarginResult,
    RatioResult,
    is_sustained_oscillation,
    measure_late_window,
    measure_margin,
    room_faster_than,
)

START = stability.JUDGE_FROM_SECONDS
END = stability.DURATION_SECONDS
PERIOD_SECONDS = 1800.0


def _series(
    room: Callable[[float], float], valve: Callable[[float], float]
) -> TimeSeries:
    """Sample room and valve every minute over the whole step run."""
    t = [60.0 * i for i in range(int(END / 60.0) + 1)]
    return TimeSeries(
        t_s=t,
        T_room=[room(x) for x in t],
        T_setpoint=[21.0] * len(t),
        valve_percent=[float(round(valve(x))) for x in t],
        heat_to_room_K_per_min=[0.0] * len(t),
    )


def _cycle(amplitude: float, decay_seconds: float | None = None) -> TimeSeries:
    """A room and valve cycling with the given amplitude around 21 °C / 30 %."""

    def envelope(t: float) -> float:
        if decay_seconds is None:
            return 1.0
        return math.exp(-(t - START) / decay_seconds)

    def phase(t: float) -> float:
        return math.sin(2.0 * math.pi * t / PERIOD_SECONDS)

    return _series(
        lambda t: 21.0 + amplitude * envelope(t) * phase(t),
        lambda t: 30.0 - 100.0 * amplitude * envelope(t) * phase(t),
    )


def test_a_sustained_cycle_oscillates() -> None:
    """A cycle whose amplitude holds through the window is a limit cycle."""
    window = measure_late_window(_cycle(0.1), START, END)
    assert window.room_swing_kelvin == pytest.approx(0.2, abs=0.005)
    assert window.late_room_swing_kelvin == pytest.approx(
        window.early_room_swing_kelvin, abs=0.005
    )
    assert window.valve_swing_percent == pytest.approx(20.0, abs=1.0)
    assert is_sustained_oscillation(window)


def test_a_damped_cycle_does_not_oscillate() -> None:
    """A cycle that dies out within the window is not sustained."""
    window = measure_late_window(_cycle(0.3, decay_seconds=3600.0), START, END)
    assert window.room_swing_kelvin >= stability.ROOM_SWING_THRESHOLD_KELVIN
    assert window.valve_swing_percent >= stability.VALVE_SWING_THRESHOLD_PERCENT
    assert window.late_room_swing_kelvin < 0.1 * window.early_room_swing_kelvin
    assert not is_sustained_oscillation(window)


def test_a_dithering_valve_in_a_settled_room_does_not_oscillate() -> None:
    """One whole percent of valve dither travels but leaves the room settled."""
    series = _series(
        lambda t: 21.0 + 0.005 * math.sin(t / 300.0),
        lambda t: 28.0 + (int(t / 120.0) % 2),
    )
    window = measure_late_window(series, START, END)
    assert window.valve_travel_percent_per_hour == pytest.approx(30.0, abs=1.0)
    assert not is_sustained_oscillation(window)


@pytest.mark.parametrize(
    ("room_swing", "valve_swing", "late_share", "oscillates"),
    [
        pytest.param(0.04, 4.0, 0.5, True, id="at-every-threshold"),
        pytest.param(0.039, 4.0, 1.0, False, id="room-below"),
        pytest.param(0.5, 3.9, 1.0, False, id="valve-below"),
        pytest.param(0.5, 50.0, 0.49, False, id="decaying"),
    ],
)
def test_the_criterion_needs_room_swing_valve_swing_and_no_decay(
    room_swing: float, valve_swing: float, late_share: float, oscillates: bool
) -> None:
    """Each of the three conditions alone keeps a window from oscillating."""
    window = LateWindow(
        room_swing_kelvin=room_swing,
        early_room_swing_kelvin=room_swing,
        late_room_swing_kelvin=late_share * room_swing,
        valve_swing_percent=valve_swing,
        valve_travel_percent_per_hour=0.0,
    )
    assert is_sustained_oscillation(window) is oscillates


def test_the_window_needs_samples_in_both_halves() -> None:
    """A window past the end of the series is rejected."""
    with pytest.raises(ValueError, match="two samples"):
        measure_late_window(_cycle(0.1), END, END + 3600.0)


def _ratio(ratio: float, oscillates: bool) -> RatioResult:
    swing = 1.0 if oscillates else 0.0
    return RatioResult(
        ratio=ratio,
        tau_room_minutes=480.0 / ratio,
        window=LateWindow(swing, swing, swing, 100.0 * swing, 0.0),
    )


@pytest.mark.parametrize(
    ("oscillating", "stable_up_to"),
    [
        pytest.param((), 6.0, id="none"),
        pytest.param((4.0, 6.0), 3.0, id="from-4"),
        pytest.param((4.0,), 3.0, id="only-4"),
        pytest.param((1.0, 2.0, 3.0, 4.0, 6.0), None, id="all"),
    ],
)
def test_stable_up_to_is_the_last_ratio_before_the_first_cycle(
    oscillating: tuple[float, ...], stable_up_to: float | None
) -> None:
    """A stable room past the first oscillating one does not raise the margin."""
    margin = MarginResult(
        "row",
        480.0,
        tuple(_ratio(r, r in oscillating) for r in (6.0, 1.0, 2.0, 4.0, 3.0)),
    )
    assert margin.stable_up_to == stable_up_to


def test_the_room_differs_from_the_prior_only_in_its_time_constant() -> None:
    """Every other parameter of the room is the prior's."""
    prior = make_plant_prior()
    room = room_faster_than(prior, 4.0)
    assert room.tau_room_min == prior.tau_room_min / 4.0
    assert room.tau_rad_min == prior.tau_rad_min
    assert room.gain_heater == prior.gain_heater
    assert room.coupling_rad_room == prior.coupling_rad_room
    assert room.T_water == prior.T_water
    assert room.tau_wall_min == 0.0
    assert room.valve_command_delay_s == 0.0


def test_a_row_without_a_prior_is_measured_against_the_default_prior() -> None:
    """TPI has no plant prior; its rooms derive from make_plant_prior()."""
    margin = measure_margin(TpiAdapter, ratios=(2.0,), step_s=60.0)
    assert margin.prior_tau_room_minutes == make_plant_prior().tau_room_min
    assert margin.ratios[0].tau_room_minutes == make_plant_prior().tau_room_min / 2.0


def test_mpc_v2_holds_the_room_of_its_prior_and_cycles_in_a_six_times_faster_one():
    """The default prior settles at 1× and limit-cycles at 6×."""
    margin = measure_margin(MpcV2Adapter, ratios=(1.0, 6.0), step_s=60.0)
    by_ratio = {r.ratio: r for r in margin.ratios}
    assert not by_ratio[1.0].oscillates
    assert by_ratio[6.0].oscillates
    assert margin.stable_up_to == 1.0


def _run(argv: list[str]) -> tuple[int, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        rc = stability.main(argv)
    return rc, out.getvalue() + err.getvalue()


def test_main_reports_the_margin_of_a_prior_tau_row() -> None:
    """A sweep row is measured on its own when no controller is named."""
    rc, out = _run(["--mpc-v2-prior-tau", "240", "--ratio", "1", "--step-s", "60"])
    assert rc == 0
    assert "mpc_v2@tau240 (prior τ 240 min): stable up to at least 1×" in out
    assert "mpc_v2+cold_start" not in out


@pytest.mark.parametrize(
    "argv",
    [
        pytest.param(["--ratio", "0"], id="ratio-zero"),
        pytest.param(["--mpc-v2-prior-tau", "nan"], id="tau-nan"),
        pytest.param(["--step-s", "-1"], id="step-negative"),
        pytest.param(["--controller", "mpc_v2@tau60"], id="unregistered"),
    ],
)
def test_main_rejects_unusable_arguments(argv: list[str]) -> None:
    """Bad values and unregistered rows exit with code 2."""
    rc, _ = _run(argv)
    assert rc == 2
