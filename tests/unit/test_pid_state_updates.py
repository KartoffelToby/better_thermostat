"""Per-cycle state updates inside compute_pid.

Two writes happen alongside the control output: the slope EMA and the
error sign kept for the next cycle. The integral crosses the target by
integration alone, without a cut at the crossing.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.calibration.pid import (
    D_SMOOTHING_INTERVAL_S,
    PIDParams,
    PIDState,
    compute_pid,
    observe_standby,
)

_PID_LOGGER = "custom_components.better_thermostat.utils.calibration.pid"
_PARAMS = PIDParams(auto_tune=False, min_hold_time_s=0.0)


class _RefusesSlopeWrite(PIDState):
    """A state whose slope EMA cannot be written."""

    def __setattr__(self, name, value):
        if name == "ema_slope" and value is not None:
            raise ValueError("boom")
        super().__setattr__(name, value)


def _compute(params: PIDParams, state: PIDState, **overrides):
    """Run one cycle with a fixed clock and a rising-temperature default."""
    kwargs = {
        "inp_target_temperature": 21.0,
        "inp_room_temperature": 20.0,
        "inp_trv_temperature": 20.0,
        "inp_temperature_slope_K_per_min": 0.02,
        "key": "bt:climate.trv",
    }
    kwargs.update(overrides)
    return compute_pid(params=params, state=state, now=1000.0, **kwargs)


class TestSlopeEma:
    """The slope EMA blends the new reading into the stored one."""

    def test_first_reading_seeds_the_ema(self):
        """Without a stored value the reading is adopted as is."""
        _, _, state = _compute(_PARAMS, PIDState())
        assert state.ema_slope == pytest.approx(0.02)

    def test_further_readings_are_blended(self):
        """A stored value is blended 60/40 with the new reading."""
        _, _, state = _compute(_PARAMS, PIDState(ema_slope=0.07))
        assert state.ema_slope == pytest.approx(0.6 * 0.07 + 0.4 * 0.02)

    def test_unexpected_write_failure_propagates(self):
        """A failure that is not a type mismatch reaches the caller."""
        with pytest.raises(ValueError):
            _compute(_PARAMS, _RefusesSlopeWrite())


class TestTargetCrossing:
    """Crossing the target leaves the integral to the integration."""

    _INTEGRAL = 40.0

    def _crossing_cycle(self, previous_sign: int, room: float):
        """Run a cycle 10 s after one whose error had ``previous_sign``."""
        state = PIDState(
            last_error_sign=previous_sign,
            pid_integral=self._INTEGRAL,
            pid_last_time=990.0,
        )
        return _compute(
            _PARAMS, state, inp_target_temperature=20.0, inp_room_temperature=room
        )

    @pytest.mark.parametrize(
        ("previous_sign", "room"),
        [(1, 20.05), (-1, 19.95)],
        ids=["overshoot", "drop_below"],
    )
    def test_a_crossing_integrates_like_any_cycle(self, previous_sign, room):
        """A crossing in the steady-state band moves the integral by ki * e * dt."""
        _, debug, state = self._crossing_cycle(previous_sign, room)
        error = 20.0 - room
        expected = self._INTEGRAL + _PARAMS.ki * error * 10.0
        assert debug["anti_windup_blocked"] is False
        assert state.pid_integral == pytest.approx(expected)

    def test_a_crossing_matches_a_cycle_without_a_previous_sign(self):
        """The output after an overshoot equals the one with no sign on record."""
        _, crossed, _ = self._crossing_cycle(1, 20.05)
        _, fresh, _ = self._crossing_cycle(0, 20.05)
        assert crossed["i"] == fresh["i"]
        assert crossed["u"] == fresh["u"]


class TestErrorSign:
    """The error sign is recorded on every cycle."""

    @pytest.mark.parametrize(
        ("target", "current", "expected"),
        [(21.0, 20.0, 1), (20.0, 21.0, -1), (20.0, 20.0, 0)],
    )
    def test_sign_recorded(self, target, current, expected):
        """A positive, negative, and zero error each store their sign."""
        _, _, state = _compute(
            _PARAMS,
            PIDState(),
            inp_target_temperature=target,
            inp_room_temperature=current,
        )
        assert state.last_error_sign == expected


class TestStandbyObservation:
    """Standby keeps the measurement chain following the room."""

    def test_a_reading_moves_the_measurement_chain(self):
        """A room temperature during standby advances the chain's time stamp."""
        state = PIDState(pid_last_meas=20.4, pid_last_time=900.0)

        observe_standby(_PARAMS, state, 20.8, now=1000.0)

        assert state.pid_last_time == 1000.0
        assert state.pid_last_meas != 20.4

    def test_the_smoothed_reading_is_followed_over_the_raw_one(self):
        """A filtered room temperature is the one the chain follows."""
        state = PIDState()

        observe_standby(
            _PARAMS, state, 20.0, now=1000.0, inp_room_temperature_filtered=21.0
        )

        assert state.pid_last_meas == 21.0

    def test_derivative_on_error_takes_the_reading_unsmoothed(self):
        """With the D channel on the error, standby stores the reading as is."""
        params = PIDParams(auto_tune=False, d_on_measurement=False)
        state = PIDState(pid_last_meas=20.0, pid_last_time=900.0)

        observe_standby(params, state, 21.0, now=1000.0)

        assert (state.pid_last_meas, state.pid_last_time) == (21.0, 1000.0)

    def test_the_smoothing_factor_weights_the_new_reading(self):
        """A valid smoothing factor sets the weight of the new reading."""
        params = PIDParams(auto_tune=False, d_smoothing_alpha=0.25)
        state = PIDState(pid_last_meas=20.0, pid_last_time=900.0)

        observe_standby(params, state, 21.0, now=900.0 + D_SMOOTHING_INTERVAL_S)

        assert state.pid_last_meas == pytest.approx(20.25)

    def test_a_reading_a_second_later_moves_the_smoothed_value_a_second_s_worth(self):
        """The weight of a reading follows the time since the previous one."""
        params = PIDParams(auto_tune=False, d_smoothing_alpha=0.5)
        state = PIDState(pid_last_meas=20.0, pid_last_time=900.0)

        observe_standby(params, state, 21.0, now=901.0)

        weight = 1.0 - 0.5 ** (1.0 / D_SMOOTHING_INTERVAL_S)
        assert state.pid_last_meas == pytest.approx(20.0 + weight)

    def test_a_reading_a_tenth_of_a_second_later_moves_it_a_tenth_s_worth(self):
        """An interval shorter than a second is not rounded up to one."""
        params = PIDParams(auto_tune=False, d_smoothing_alpha=0.5)
        state = PIDState(pid_last_meas=20.0, pid_last_time=900.0)

        observe_standby(params, state, 21.0, now=900.1)

        weight = 1.0 - 0.5 ** (0.1 / D_SMOOTHING_INTERVAL_S)
        assert state.pid_last_meas == pytest.approx(20.0 + weight)

    def test_standby_starts_auto_tuning_over(self):
        """A side of the target seen before standby is no overshoot after it.

        The tuning interval restarts as well, so a long standby does not
        let the first cycle after it tune at once.
        """
        state = PIDState(pid_last_time=900.0, last_delta_sign=1, last_tune_ts=0.0)

        observe_standby(_PARAMS, state, 21.0, now=86_400.0)

        assert (state.last_delta_sign, state.last_tune_ts) == (None, 86_400.0)


class TestDebugRecord:
    """The debug record of a cycle."""

    def test_a_record_that_cannot_be_built_is_marked_and_the_output_kept(self):
        """An infinite hold time has no whole number of remaining seconds.

        The cycle still computes its output; only the debug record falls back
        to saying it could not be built.
        """
        params = PIDParams(auto_tune=False, min_hold_time_s=float("inf"))

        percent, debug, state = _compute(params, PIDState())

        assert percent > 0.0
        assert state.last_output_change_ts == 1000.0
        assert debug == {"mode": "pid", "error": "debug_failed"}
