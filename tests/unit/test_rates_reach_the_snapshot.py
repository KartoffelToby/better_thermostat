"""A value in K/min reaches the detection as the thermostat holds it.

A room loses a few thousandths of a kelvin a minute. The converter that puts
temperatures on a grid of 0.01 made 0 of every rate below 0.005, so the
detection never saw what the room had taught.
"""

from __future__ import annotations

from hypothesis import given, settings, strategies as st
import pytest

from custom_components.better_thermostat.core.snapshot import WorldSnapshot
from tests.snapshot_source import SnapshotSource

TRV = "climate.trv"
ROOM_TEMPERATURE = 21.0


def _snapshot(
    *, heat_loss_rate: float = 0.01, temperature_slope: float | None = None
) -> WorldSnapshot:
    """Return the product's snapshot of a tight room, 16 K warmer than outdoors.

    The time constant sits at its bound, so the learned rate decides.
    """
    return SnapshotSource((TRV,)).snapshot(
        now_monotonic=1000.0,
        target=ROOM_TEMPERATURE,
        room_temperature=ROOM_TEMPERATURE,
        trv_temperatures={TRV: ROOM_TEMPERATURE},
        valve_percent=0.0,
        heat_loss_rate=heat_loss_rate,
        temperature_slope=temperature_slope,
        cooling_time_constant_minutes=2000.0,
        outdoor_temperature=5.0,
    )


def _expected_passive_slope(snapshot: WorldSnapshot) -> float | None:
    assert snapshot.thermal_evidence is not None
    return snapshot.thermal_evidence.expected_passive_slope_kelvin_per_min


@pytest.mark.parametrize("learned", [0.0013, 0.0024, 0.0049])
def test_a_learned_rate_of_a_tight_room_is_the_fall_the_detection_expects(
    learned: float,
) -> None:
    """The recorded rooms learned 0.0013 to 0.0025 K/min."""
    assert _expected_passive_slope(_snapshot(heat_loss_rate=learned)) == -learned


@pytest.mark.parametrize("slope", [0.0013, -0.0024, 0.0049])
def test_the_slope_of_the_room_is_the_slope_the_kernel_reads(slope: float) -> None:
    """The room's own slope is as small as its learned rate."""
    assert _snapshot(temperature_slope=slope).temperature_slope == slope


@settings(max_examples=200, deadline=None)
@given(
    rate=st.floats(min_value=0.001, max_value=0.0079),
    slope=st.floats(min_value=-0.2, max_value=0.2),
)
def test_no_rate_and_no_slope_is_rounded_on_its_way(rate: float, slope: float) -> None:
    """Whatever the room taught and does, the snapshot holds the same number."""
    snapshot = _snapshot(heat_loss_rate=rate, temperature_slope=slope)

    assert _expected_passive_slope(snapshot) == -rate
    assert snapshot.temperature_slope == slope


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), float("-inf")])
def test_a_rate_that_is_no_number_is_unknown(bad: float) -> None:
    """The snapshot takes no value that no comparison can read."""
    snapshot = _snapshot(heat_loss_rate=bad, temperature_slope=bad)

    assert snapshot.temperature_slope is None
    assert _expected_passive_slope(snapshot) == pytest.approx(-16.0 / 2000.0)
