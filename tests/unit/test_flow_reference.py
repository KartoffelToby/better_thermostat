"""The flow temperature MPC v2 models, read off a flow temperature sensor."""

import math

import pytest

from custom_components.better_thermostat.utils.calibration.flow_reference import (
    FlowReference,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    DEFAULT_FLOW_TEMPERATURE,
)

START = 1_700_000_000.0
CYCLE_S = 300.0
DAY_S = 86400.0


def _run(reference, flow, duration_seconds, start=START):
    """Feed ``flow(seconds)`` every control cycle and return what is modelled."""
    return [
        reference.update(flow(k * CYCLE_S), start + k * CYCLE_S)
        for k in range(int(duration_seconds / CYCLE_S))
    ]


@pytest.mark.parametrize("flow", [30.0, 35.0, 52.0, 65.0, 80.0])
def test_a_constant_flow_temperature_is_the_default_source(flow):
    """A heating system that runs one flow temperature needs no sensor."""
    modelled = _run(FlowReference(), lambda _s: flow, DAY_S)

    assert modelled == pytest.approx([DEFAULT_FLOW_TEMPERATURE] * len(modelled))


def test_the_excess_over_the_room_scales_the_modelled_one():
    """Water 1.5 times as far above the room is modelled 1.5 times as far."""
    reference = FlowReference(mean=41.0, observed_seconds=3 * DAY_S)

    assert reference.update(51.0, START) == pytest.approx(21.0 + 1.5 * 44.0)


@pytest.mark.parametrize(
    ("flow", "ratio"), [(90.0, 2.0), (22.0, 0.25), (10.0, 0.25)], ids=str
)
def test_the_modelled_temperature_stays_bounded(flow, ratio):
    reference = FlowReference(mean=35.0, observed_seconds=3 * DAY_S)

    assert reference.update(flow, START) == pytest.approx(21.0 + ratio * 44.0)


def test_a_cycling_burner_barely_moves_the_modelled_temperature():
    """The valve must not follow a burner that switches on and off."""
    modelled = _run(
        FlowReference(), lambda s: 60.0 if s % 1200.0 < 600.0 else 40.0, 2 * DAY_S
    )[-48:]

    assert max(modelled) - min(modelled) < 5.0


def test_a_night_setback_reaches_the_model():
    """Colder water for hours is what the sensor is there to report."""
    reference = FlowReference(mean=50.0, observed_seconds=3 * DAY_S)

    modelled = _run(reference, lambda _s: 35.0, 2 * 3600.0)

    assert modelled[-1] == pytest.approx(21.0 + 14.0 / 29.0 * 44.0, abs=2.0)


def test_the_mean_follows_the_heating_curve_over_days():
    reference = FlowReference(mean=40.0, observed_seconds=3 * DAY_S)

    modelled = _run(reference, lambda _s: 50.0, 14 * DAY_S)

    assert reference.mean == pytest.approx(50.0, abs=0.2)
    assert modelled[-1] == pytest.approx(DEFAULT_FLOW_TEMPERATURE, abs=0.5)


def test_every_second_counts_the_same_until_the_mean_is_old_enough():
    """The first reading of a new installation does not linger for days."""
    reference = FlowReference()

    _run(reference, lambda s: 30.0 if s < 6 * 3600.0 else 50.0, DAY_S)

    assert reference.mean == pytest.approx(45.0, abs=0.2)


def test_water_standing_in_the_pipe_leaves_the_mean_alone():
    reference = FlowReference(mean=50.0, observed_seconds=3 * DAY_S)

    _run(reference, lambda _s: 22.0, 5 * DAY_S)

    assert reference.mean == 50.0


@pytest.mark.parametrize("reading", [None, math.nan, math.inf, -20.0, 200.0], ids=str)
def test_an_unusable_reading_holds_the_last_one_for_an_hour(reading):
    reference = FlowReference(mean=40.0, observed_seconds=3 * DAY_S)
    last = reference.update(50.0, START)

    assert reference.update(reading, START + 1800.0) == last
    assert reference.update(reading, START + 3601.0) == DEFAULT_FLOW_TEMPERATURE
    assert reference.mean == 40.0


def test_another_sensor_starts_the_reference_over():
    """The mean of one heating circuit does not judge the water of another."""
    reference = FlowReference(mean=40.0, observed_seconds=3 * DAY_S, source="old")
    reference.update(40.0, START)

    reference.read_from("new")

    assert reference.update(60.0, START + CYCLE_S) == DEFAULT_FLOW_TEMPERATURE
    assert (reference.mean, reference.observed_seconds) == (60.0, 0.0)


def test_without_any_reading_the_default_is_modelled():
    assert FlowReference().update(None, START) == DEFAULT_FLOW_TEMPERATURE


def test_the_first_reading_after_an_outage_does_not_take_the_mean_over():
    reference = FlowReference(mean=40.0, observed_seconds=3 * DAY_S)
    reference.update(40.0, START)

    reference.update(60.0, START + 2 * DAY_S)

    assert reference.mean == pytest.approx(40.0 + 20.0 / 72.0)


def test_a_clock_set_back_leaves_the_mean_as_it_is():
    reference = FlowReference(mean=40.0, observed_seconds=3 * DAY_S)
    reference.update(40.0, START)

    reference.update(60.0, START - 3600.0)

    assert reference.mean == 40.0


@pytest.mark.parametrize(
    ("mean", "observed_seconds", "restored"),
    [
        (48.5, 7200.0, FlowReference(48.5, 7200.0)),
        (48.5, -5.0, FlowReference(48.5, 0.0)),
        (48.5, 1e12, FlowReference(48.5, 3 * DAY_S)),
        (None, 7200.0, FlowReference()),
        (48.5, None, FlowReference()),
        (21.0, 7200.0, FlowReference()),
        (500.0, 7200.0, FlowReference()),
    ],
)
def test_a_stored_mean_is_checked_before_use(mean, observed_seconds, restored):
    assert FlowReference.from_stored(mean, observed_seconds) == restored
