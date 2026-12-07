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
from tests.benchmark.adapters.base import ControllerAdapter
from tests.benchmark.adapters.baselines import IdealOracleAdapter
from tests.benchmark.adapters.mpc_v2_adapter import MpcV2Adapter
from tests.benchmark.adapters.tpi_adapter import TpiAdapter
from tests.benchmark.metrics import TimeSeries
from tests.benchmark.plant import PlantParams
from tests.benchmark.stability import (
    LateWindow,
    MarginResult,
    RatioResult,
    is_sustained_oscillation,
    measure_late_window,
    measure_margin,
    render_margin,
    room_faster_than,
    turning_points,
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


def _cycle(
    amplitude: float,
    decay_seconds: float | None = None,
    period_seconds: float = PERIOD_SECONDS,
) -> TimeSeries:
    """A room and valve cycling with the given amplitude around 21 °C / 30 %."""

    def envelope(t: float) -> float:
        if decay_seconds is None:
            return 1.0
        return math.exp(-(t - START) / decay_seconds)

    def phase(t: float) -> float:
        return math.sin(2.0 * math.pi * t / period_seconds)

    return _series(
        lambda t: 21.0 + amplitude * envelope(t) * phase(t),
        lambda t: 30.0 - 100.0 * amplitude * envelope(t) * phase(t),
    )


def test_a_sustained_cycle_oscillates() -> None:
    """A cycle whose amplitude holds through the window is a limit cycle."""
    window = measure_late_window(_cycle(0.1), START, END)
    assert window.room_swing_kelvin == pytest.approx(0.2, abs=0.005)
    assert window.early_room_swing_kelvin == pytest.approx(0.2, abs=0.005)
    assert window.late_room_swing_kelvin == pytest.approx(0.2, abs=0.005)
    assert window.room_reversals >= 2 * 8 - 1
    assert window.valve_swing_percent == pytest.approx(20.0, abs=1.0)
    assert window.valve_reversals >= stability.MIN_REVERSALS
    assert is_sustained_oscillation(window)


def test_a_damped_cycle_does_not_oscillate() -> None:
    """A cycle that dies out within the window is not sustained."""
    window = measure_late_window(_cycle(0.3, decay_seconds=3600.0), START, END)
    assert window.room_swing_kelvin >= stability.ROOM_SWING_THRESHOLD_KELVIN
    assert window.valve_swing_percent >= stability.VALVE_SWING_THRESHOLD_PERCENT
    assert not is_sustained_oscillation(window)


def test_a_slowly_damped_cycle_does_not_oscillate() -> None:
    """A 2 h cycle decaying over 6 h still reverses, but its swing shrinks."""
    window = measure_late_window(
        _cycle(0.3, decay_seconds=6 * 3600.0, period_seconds=7200.0), START, END
    )
    assert window.room_reversals >= stability.MIN_REVERSALS
    assert window.valve_reversals >= stability.MIN_REVERSALS
    assert window.late_room_swing_kelvin < (
        stability.SUSTAINED_SWING_SHARE * window.early_room_swing_kelvin
    )
    assert not is_sustained_oscillation(window)


def test_a_monotonic_settle_does_not_oscillate() -> None:
    """A room creeping onto its target without a reversal is settling."""

    def decay(t: float) -> float:
        return math.exp(-(t - START) / (6 * 3600.0))

    window = measure_late_window(
        _series(lambda t: 21.0 - 0.2 * decay(t), lambda t: 30.0 + 15.0 * decay(t)),
        START,
        END,
    )
    assert window.room_swing_kelvin >= stability.ROOM_SWING_THRESHOLD_KELVIN
    assert window.valve_swing_percent >= stability.VALVE_SWING_THRESHOLD_PERCENT
    assert window.room_reversals == 0
    assert window.valve_reversals == 0
    assert not is_sustained_oscillation(window)


def test_a_dithering_valve_in_a_settled_room_does_not_oscillate() -> None:
    """One whole percent of valve dither travels but leaves the room settled."""
    series = _series(
        lambda t: 21.0 + 0.005 * math.sin(t / 300.0),
        lambda t: 28.0 + (int(t / 120.0) % 2),
    )
    window = measure_late_window(series, START, END)
    assert window.valve_travel_percent_per_hour == pytest.approx(30.0, abs=1.0)
    assert window.valve_reversals == 0
    assert not is_sustained_oscillation(window)


@pytest.mark.parametrize(
    ("values", "points"),
    [
        pytest.param([0.0, 1.0, 2.0, 3.0], [], id="monotonic"),
        pytest.param([0.0, 2.0, 0.0, 2.0, 0.0], [1, 2, 3], id="zigzag"),
        pytest.param([0.0, 2.0, 1.5, 2.5, 0.0], [3], id="wobble-below-hysteresis"),
        pytest.param([2.0, 0.0, 2.0], [1], id="starts-falling"),
    ],
)
def test_turning_points_need_a_reversal_of_the_hysteresis(
    values: list[float], points: list[int]
) -> None:
    """The start of the first trend is no reversal, and a smaller wobble none."""
    assert turning_points(values, 1.0) == points


@pytest.mark.parametrize(
    ("room_reversals", "valve_reversals", "late_share", "oscillates"),
    [
        pytest.param(4, 4, 0.8, True, id="at-every-threshold"),
        pytest.param(3, 4, 1.0, False, id="room-reverses-too-rarely"),
        pytest.param(4, 3, 1.0, False, id="valve-reverses-too-rarely"),
        pytest.param(4, 4, 0.79, False, id="decaying"),
    ],
)
def test_the_criterion_needs_reversals_and_no_decay(
    room_reversals: int, valve_reversals: int, late_share: float, oscillates: bool
) -> None:
    """Each of the three conditions alone keeps a window from oscillating."""
    window = LateWindow(
        room_swing_kelvin=0.5,
        early_room_swing_kelvin=0.5,
        late_room_swing_kelvin=late_share * 0.5,
        room_reversals=room_reversals,
        valve_swing_percent=50.0,
        valve_reversals=valve_reversals,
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
        window=LateWindow(
            room_swing_kelvin=swing,
            early_room_swing_kelvin=swing,
            late_room_swing_kelvin=swing,
            room_reversals=int(10 * swing),
            valve_swing_percent=100.0 * swing,
            valve_reversals=int(10 * swing),
            valve_travel_percent_per_hour=0.0,
        ),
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
    assert not margin.has_own_prior
    assert "tpi (no prior; rooms scaled from the default 480 min)" in render_margin(
        [margin]
    )


def test_a_plant_aware_row_gets_the_room_under_test() -> None:
    """The oracle is built for every room, as the runner builds it."""
    built: list[PlantParams] = []

    def oracle(plant: PlantParams) -> IdealOracleAdapter:
        built.append(plant)
        return IdealOracleAdapter(plant_params=plant)

    measure_margin(
        IdealOracleAdapter, ratios=(2.0, 4.0), step_s=60.0, plant_aware_factory=oracle
    )
    prior = make_plant_prior()
    assert built == [room_faster_than(prior, 2.0), room_faster_than(prior, 4.0)]


def test_main_builds_a_plant_aware_row_for_each_room(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """main() hands the room to a row registered as plant-aware."""
    built: list[float] = []
    real = stability.PLANT_AWARE_FACTORIES["ideal_oracle"]

    def recording(plant: PlantParams) -> ControllerAdapter:
        built.append(plant.tau_room_min)
        return real(plant)

    monkeypatch.setitem(stability.PLANT_AWARE_FACTORIES, "ideal_oracle", recording)
    rc, _ = _run(["--controller", "ideal_oracle", "--ratio", "2", "--step-s", "60"])
    assert rc == 0
    assert built == [make_plant_prior().tau_room_min / 2.0]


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
