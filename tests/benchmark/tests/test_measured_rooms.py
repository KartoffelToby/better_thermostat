"""The measured rooms reproduce the fifths of the fitted rooms they stand for.

Each measured profile was chosen so that its room and wall reproduce, for
one fifth of the 56 fitted rooms (sorted by how fast they answer a step in
radiator temperature), that fifth's median fast and slow time constant,
the share of the response the fast one carries, and the steady-state gain
from radiator to room. These tests recompute all four from the plant
parameters, so a changed profile has to keep what was measured.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import pytest

from tests.benchmark.plant import (
    PROFILE_MEASURED_P10,
    PROFILE_MEASURED_P30,
    PROFILE_MEASURED_P50,
    PROFILE_MEASURED_P70,
    PROFILE_MEASURED_P90,
    PlantParams,
)
from tests.benchmark.runner import MEASURED_ROOMS, PLANT_PROFILES, is_measured


@dataclass(frozen=True)
class _Fifth:
    """Median response of one fifth of the fitted rooms."""

    fast_min: float
    slow_min: float
    fast_share: float
    gain: float


# The fifths' medians from the fit (DESIGN.md §8).
_FIFTHS = {
    "measured_p10": (PROFILE_MEASURED_P10, _Fifth(155.0, 2410.0, 0.64, 0.51)),
    "measured_p30": (PROFILE_MEASURED_P30, _Fifth(72.0, 1934.0, 0.25, 0.59)),
    "measured_p50": (PROFILE_MEASURED_P50, _Fifth(77.0, 2495.0, 0.26, 0.56)),
    "measured_p70": (PROFILE_MEASURED_P70, _Fifth(88.0, 2974.0, 0.19, 0.50)),
    "measured_p90": (PROFILE_MEASURED_P90, _Fifth(119.0, 5160.0, 0.20, 0.53)),
}


@dataclass(frozen=True)
class _Response:
    """Room response to a unit step in radiator temperature, outdoor held at 0."""

    rates: tuple[float, float]  # eigenvalues, fast first, 1/min
    amplitudes: tuple[float, float]
    gain: float

    def at(self, minutes: float) -> float:
        return self.gain + sum(
            a * math.exp(rate * minutes)
            for a, rate in zip(self.amplitudes, self.rates, strict=True)
        )


def _response(p: PlantParams) -> _Response:
    """Solve the room and wall nodes of the RC3 plant for a radiator step.

    With the radiator temperature as input the two nodes form
    ``x' = A x + B``, ``A = [[-(c + r) / τ_r, r / τ_r], [r / τ_w, -(r + 1) / τ_w]]``
    and ``B = [c / τ_r, 0]``.
    """
    c, r = p.coupling_rad_room, p.r_room_wall
    a11, a12 = -(c + r) / p.tau_room_min, r / p.tau_room_min
    a21, a22 = r / p.tau_wall_min, -(r + 1.0) / p.tau_wall_min
    trace, det = a11 + a22, a11 * a22 - a12 * a21
    root = math.sqrt(trace * trace / 4.0 - det)
    fast, slow = trace / 2.0 - root, trace / 2.0 + root
    gain = c / (c + r / (1.0 + r))
    # y(0) = 0 and y'(0) = c / τ_r fix the two amplitudes.
    a_fast = (c / p.tau_room_min + slow * gain) / (fast - slow)
    return _Response((fast, slow), (a_fast, -gain - a_fast), gain)


def _half_response_minutes(response: _Response) -> float:
    low, high = 0.0, 1.0e6
    for _ in range(200):
        mid = (low + high) / 2.0
        if response.at(mid) < response.gain / 2.0:
            low = mid
        else:
            high = mid
    return low


@pytest.mark.parametrize("room", sorted(_FIFTHS))
def test_a_measured_room_reproduces_its_fifth(room: str) -> None:
    """Time constants within 2 %, fast share and gain within 0.01."""
    params, fifth = _FIFTHS[room]
    response = _response(params)
    fast_rate, slow_rate = response.rates
    assert -1.0 / fast_rate == pytest.approx(fifth.fast_min, rel=0.02)
    assert -1.0 / slow_rate == pytest.approx(fifth.slow_min, rel=0.02)
    share = response.at(-3.0 / fast_rate) / response.gain
    assert share == pytest.approx(fifth.fast_share, abs=0.01)
    assert response.gain == pytest.approx(fifth.gain, abs=0.01)


def test_the_fifths_run_from_fast_to_slow() -> None:
    """Each fifth's room needs longer than the one before to answer half a step.

    The profiles reproduce the modes rather than each fifth's median
    half-response time, so only the order is held here.
    """
    halves = [
        _half_response_minutes(_response(_FIFTHS[room][0])) for room in MEASURED_ROOMS
    ]
    assert halves == sorted(halves)


def test_the_measured_rooms_are_the_registered_ones() -> None:
    """The registry names the five measured rooms and marks only them measured."""
    assert set(_FIFTHS) == set(MEASURED_ROOMS)
    for room in MEASURED_ROOMS:
        assert PLANT_PROFILES[room] is _FIFTHS[room][0]
    assert [name for name in PLANT_PROFILES if is_measured(name)] == list(
        MEASURED_ROOMS
    )
    assert not is_measured("underfloor")


def test_the_measured_rooms_share_the_assumed_radiator() -> None:
    """The data cannot identify the radiator, so every room keeps the same one."""
    sides = {(p.tau_rad_min, p.gain_heater, p.T_water) for p, _ in _FIFTHS.values()}
    assert sides == {(15.0, 2.0, 65.0)}
