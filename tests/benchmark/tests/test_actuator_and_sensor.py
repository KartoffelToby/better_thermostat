"""Actuator profile + sensor edge-case tests.

The single-TRV scenarios exercise most actuator/sensor paths implicitly,
but several branches (deadband, threshold profile, jitter, dropout) are
only hit under specific param combinations these unit tests pin down.
"""

from __future__ import annotations

import math
from statistics import pstdev

import pytest

from tests.benchmark.actuator import Actuator, ActuatorParams, ActuatorProfile
from tests.benchmark.sensor import Sensor, SensorParams, trv_sensor_reading


def test_actuator_linear_default():
    """Actuator linear default."""
    a = Actuator(ActuatorParams())
    assert a.apply(0.0) == 0.0
    assert a.apply(50.0) == 0.5
    assert a.apply(100.0) == 1.0


def test_actuator_clamps_input_range():
    """Actuator clamps input range."""
    a = Actuator(ActuatorParams())
    assert a.apply(-10.0) == 0.0
    assert a.apply(110.0) == 1.0


def test_actuator_threshold_profile():
    """Actuator threshold profile."""
    a = Actuator(
        ActuatorParams(profile=ActuatorProfile.THRESHOLD, dead_zone_percent=20.0)
    )
    assert a.apply(10.0) == 0.0  # inside dead zone → zero flow
    # Just above dead zone: small but nonzero.
    out = a.apply(25.0)
    assert 0.0 < out < 0.1
    # Full open.
    assert abs(a.apply(100.0) - 1.0) < 1e-6


def test_actuator_quadratic_profile():
    """Actuator quadratic profile."""
    a = Actuator(ActuatorParams(profile=ActuatorProfile.QUADRATIC))
    assert abs(a.apply(50.0) - 0.25) < 1e-9
    assert a.apply(100.0) == 1.0


def test_actuator_equal_percentage_curve():
    """Actuator equal percentage curve."""
    a = Actuator(
        ActuatorParams(
            profile=ActuatorProfile.EQUAL_PERCENTAGE, equal_percentage_exponent=3.0
        )
    )
    assert abs(a.apply(50.0) - 0.125) < 1e-9
    assert a.apply(100.0) == 1.0


def test_actuator_deadband_zeroes_low_commands():
    """Actuator deadband zeroes low commands."""
    a = Actuator(ActuatorParams(deadband_percent=10.0))
    assert a.apply(5.0) == 0.0
    assert a.apply(9.99) == 0.0
    assert a.apply(10.0) > 0.0


def test_actuator_hysteresis_holds_last_value():
    """Actuator hysteresis holds last value."""
    a = Actuator(ActuatorParams(hysteresis_percent=5.0))
    a.apply(50.0)  # set baseline
    # Small wiggle inside the band → no movement.
    out_inside = a.apply(52.0)
    assert out_inside == 0.5
    # Step outside the band → moves.
    out_outside = a.apply(60.0)
    assert out_outside == 0.6


def test_actuator_hysteresis_does_not_hold_a_close_command():
    """A 0 % command closes the valve even inside the hysteresis band."""
    a = Actuator(ActuatorParams(hysteresis_percent=10.0))
    a.apply(60.0)
    assert a.apply(5.0) == 0.05
    # 3 % is inside the band around 5 %: the valve stays at 5 %.
    assert a.apply(3.0) == 0.05
    assert a.apply(0.0) == 0.0
    # The close moved the valve, so the band is now centred on 0 %.
    assert a.apply(4.0) == 0.0


def test_actuator_quantize_snaps_to_grid():
    """Actuator quantize snaps to grid."""
    a = Actuator(ActuatorParams(quantize_percent=10.0))
    # 12 → 10, 17 → 20.
    assert a.apply(12.0) == 0.1
    assert a.apply(17.0) == 0.2


def test_sensor_noise_path_is_deterministic():
    """Two fresh Sensor instances with identical params produce identical reads."""
    p = SensorParams(noise_std_K=0.5, sample_interval_s=30.0)
    s1 = Sensor(p)
    s2 = Sensor(p)
    a = [s1.read(t * 30.0, 20.0) for t in range(5)]
    b = [s2.read(t * 30.0, 20.0) for t in range(5)]
    assert a == b
    assert any(v != 20.0 for v in a)  # noise actually fires


def test_sensor_seed_is_deterministic_and_decorrelating():
    """Same seed → identical noise; different seeds → different realisations."""
    p = SensorParams(noise_std_K=0.5, sample_interval_s=30.0)
    same_a = [Sensor(p, seed=7).read(t * 30.0, 20.0) for t in range(5)]
    same_b = [Sensor(p, seed=7).read(t * 30.0, 20.0) for t in range(5)]
    assert same_a == same_b  # reproducible
    other = [Sensor(p, seed=99).read(t * 30.0, 20.0) for t in range(5)]
    assert other != same_a  # decorrelated across seeds


def test_sensor_dropout_returns_none():
    """Sensor dropout returns none."""
    p = SensorParams(dropout_until_t_s=600.0)
    s = Sensor(p)
    assert s.read(0.0, 20.0) is None
    assert s.read(599.999, 20.0) is None
    assert s.read(600.0, 20.0) is not None  # past dropout window


def test_sensor_jitter_changes_next_interval():
    """Sensor jitter changes next interval."""
    p = SensorParams(sample_interval_s=30.0, jitter_std_s=10.0)
    s = Sensor(p)
    # Force the first sample so the jitter recomputation runs. The RNG is
    # deterministic, so the rolled interval must differ from the nominal.
    s.read(0.0, 20.0)
    assert s._next_sample_interval_s != 30.0
    # Each subsequent sample re-rolls the interval; across several reads
    # the effective interval must keep varying, never collapsing to one
    # fixed value.
    intervals = {s._next_sample_interval_s}
    for t in range(1, 20):
        s.read(t * 30.0, 20.0)
        intervals.add(s._next_sample_interval_s)
    assert len(intervals) > 2


def test_sensor_thermal_lag_smooths_step():
    """Sensor thermal lag smooths step."""
    p = SensorParams(thermal_lag_s=120.0, sample_interval_s=30.0)
    s = Sensor(p)
    # Initial reading equals the true value (state init).
    first = s.read(0.0, 20.0)
    assert first == 20.0
    # Step the world to 22 — the sensor lags behind.
    second = s.read(30.0, 22.0)
    assert second is not None
    assert 20.0 < second < 22.0


def test_sensor_bias_and_drift_apply():
    """Sensor bias and drift apply."""
    p = SensorParams(bias_K=0.5, drift_K_per_h=0.1, sample_interval_s=30.0)
    s = Sensor(p)
    # At t=0: bias only.
    first = s.read(0.0, 20.0)
    assert first is not None
    assert abs(first - 20.5) < 1e-6
    # At t=1h: bias + 0.1 K drift.
    later = s.read(3600.0, 20.0)
    assert later is not None
    assert abs(later - 20.6) < 1e-6
    assert s.calibration_error_K(3600.0) == pytest.approx(0.6)


def test_sensor_dropout_window_with_start():
    """The dropout honours its start timestamp, not just the end."""
    p = SensorParams(dropout_from_t_s=600.0, dropout_until_t_s=1200.0)
    s = Sensor(p)
    assert s.read(0.0, 20.0) is not None  # before the outage
    assert s.read(600.0, 20.0) is None
    assert s.read(1199.0, 20.0) is None
    assert s.read(1200.0, 20.0) is not None  # after the outage


def test_thermal_lag_advances_through_dropout():
    """The sensor body keeps tracking the room during the outage."""
    p = SensorParams(
        sample_interval_s=0.0,
        thermal_lag_s=60.0,
        dropout_from_t_s=10.0,
        dropout_until_t_s=600.0,
    )
    s = Sensor(p)
    s.read(0.0, 20.0)  # initialise the lag state at 20 °C
    # Room steps to 25 °C during the outage.
    for t in range(10, 600, 30):
        assert s.read(float(t), 25.0) is None
    after = s.read(600.0, 25.0)
    # ~10 lag time-constants passed → the first post-outage reading must
    # reflect the new room temperature, not the pre-outage state.
    assert after is not None
    assert after > 24.0


def test_actuator_params_reject_out_of_range_percent_fields():
    """Percent-domain fields outside [0, 100] fail at construction."""
    with pytest.raises(ValueError):
        ActuatorParams(deadband_percent=-1.0)
    with pytest.raises(ValueError):
        ActuatorParams(dead_zone_percent=150.0)


def test_actuator_params_reject_a_dead_zone_that_leaves_no_flow_between():
    """A threshold valve opening only at 100 % has no flow between none and full."""
    with pytest.raises(ValueError, match="dead_zone_percent"):
        ActuatorParams(profile=ActuatorProfile.THRESHOLD, dead_zone_percent=100.0)


def test_actuator_params_reject_exponent_below_one():
    """An equal-percentage exponent below 1 fails at construction."""
    with pytest.raises(ValueError):
        ActuatorParams(equal_percentage_exponent=0.5)


def test_actuator_params_reject_non_finite_values():
    """NaN or infinite parameters fail at construction."""
    with pytest.raises(ValueError):
        ActuatorParams(hysteresis_percent=float("nan"))


def test_sensor_noise_std_matches_parameter():
    """The empirical noise standard deviation equals ``noise_std_K``.

    The cubic-shaped LCG kick is rescaled by sqrt(7) so the parameter is
    a true standard deviation; samples stay bounded at sqrt(7) * std.
    """
    std_K = 0.5
    p = SensorParams(noise_std_K=std_K, sample_interval_s=0.0)
    s = Sensor(p, seed=3)
    readings = [s.read(float(t), 20.0) for t in range(1, 20001)]
    samples = [r - 20.0 for r in readings if r is not None]
    assert len(samples) == len(readings)
    assert abs(pstdev(samples) - std_K) < 0.02
    assert max(abs(x) for x in samples) <= std_K * math.sqrt(7.0) + 1e-9


def test_sensor_jitter_kick_is_bounded():
    """Rolled sample intervals stay within sqrt(7) * jitter_std_s of nominal."""
    p = SensorParams(sample_interval_s=60.0, jitter_std_s=10.0)
    s = Sensor(p)
    bound = 10.0 * math.sqrt(7.0) + 1e-9
    for t in range(200):
        s.read(t * 60.0, 20.0)
        assert abs(s._next_sample_interval_s - 60.0) <= bound


def test_observed_calibration_error_follows_the_reported_value():
    """Between samples the reported drift is held, and the EMA filters it too."""
    p = SensorParams(drift_K_per_h=0.6, sample_interval_s=600.0, ema_alpha=0.5)
    s = Sensor(p)
    s.read(0.0, 20.0)
    assert s.observed_calibration_error_K == pytest.approx(0.0)
    # Within the sample interval the reading and its drift are held.
    s.read(300.0, 20.0)
    assert s.observed_calibration_error_K == pytest.approx(0.0)
    # The next sample blends 0.1 K of drift with the held 0.0 K.
    reading = s.read(600.0, 20.0)
    assert reading == pytest.approx(20.05)
    assert s.observed_calibration_error_K == pytest.approx(0.05)


def test_trv_sensor_reads_a_share_of_the_radiator_excess():
    """The TRV reads room + fraction·(radiator − room)."""
    assert trv_sensor_reading(20.0, 40.0) == pytest.approx(22.0)
    assert trv_sensor_reading(20.0, 40.0, rad_fraction=0.0) == pytest.approx(20.0)


def test_trv_sensor_reports_in_tenths():
    """The reading lands on the 0.1 K grid TRVs report on."""
    assert trv_sensor_reading(20.0, 40.4) == 22.0
    assert trv_sensor_reading(20.0, 40.6) == 22.1


def test_sensor_reports_on_its_resolution_grid():
    """A sensor with a resolution reports multiples of it."""
    sensor = Sensor(SensorParams(sample_interval_s=0.0, resolution_K=0.1))
    assert sensor.read(0.0, 20.04) == pytest.approx(20.0)
    assert sensor.read(30.0, 20.06) == pytest.approx(20.1)


def test_sensor_rejects_a_negative_resolution():
    with pytest.raises(ValueError):
        SensorParams(resolution_K=-0.1)


def test_sensor_holds_its_report_below_the_threshold():
    """A move smaller than the reporting threshold leaves the report standing."""
    sensor = Sensor(SensorParams(sample_interval_s=0.0, report_threshold_K=0.5))
    assert sensor.read(0.0, 20.0) == pytest.approx(20.0)
    assert sensor.read(30.0, 20.4) == pytest.approx(20.0)
    assert sensor.read(60.0, 20.5) == pytest.approx(20.5)


def test_sensor_heartbeat_reports_a_small_move():
    """After the heartbeat the sensor reports a sample however small its move."""
    sensor = Sensor(
        SensorParams(sample_interval_s=0.0, report_threshold_K=0.5, heartbeat_s=3600.0)
    )
    sensor.read(0.0, 20.0)
    assert sensor.read(1800.0, 20.2) == pytest.approx(20.0)
    assert sensor.read(3600.0, 20.2) == pytest.approx(20.2)


def test_sensor_reports_the_calibration_error_of_its_report():
    """The calibration error follows the report, not the unreported sample."""
    sensor = Sensor(
        SensorParams(sample_interval_s=0.0, report_threshold_K=0.5, drift_K_per_h=0.2)
    )
    sensor.read(0.0, 20.0)
    sensor.read(3600.0, 20.0)
    assert sensor.observed_calibration_error_K == pytest.approx(0.0)
    sensor.read(9000.0, 20.0)
    assert sensor.observed_calibration_error_K == pytest.approx(0.5)


@pytest.mark.parametrize("field", ["report_threshold_K", "heartbeat_s"])
def test_sensor_rejects_negative_reporting_settings(field):
    with pytest.raises(ValueError):
        SensorParams(**{field: -1.0})
