"""Send-on-delta in the PID output stage.

Once the hold time has passed, a new opening is sent only when it moves at
least ``min_write_delta_percent`` away from the opening last sent. A change
of target, a big change, a move to fully closed or to the maximum opening,
and a difference that has waited ``max_write_age_s`` are sent at once.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.calibration.pid import (
    PIDParams,
    PIDState,
    compute_pid,
)

_NOW = 10_000.0
_LAST_WRITE = 9_000.0


def _params(**overrides) -> PIDParams:
    """Return a P-only controller whose output is ``10 * error``."""
    kwargs = {
        "kp": 10.0,
        "ki": 0.0,
        "kd": 0.0,
        "auto_tune": False,
        "min_hold_time_s": 0.0,
        "min_write_delta_percent": 5.0,
    }
    kwargs.update(overrides)
    return PIDParams(**kwargs)


def _state(last_percent: float = 40.0, **overrides) -> PIDState:
    """Return a state that last sent ``last_percent`` at ``_LAST_WRITE``."""
    state = PIDState(
        last_percent=last_percent,
        last_output_change_ts=_LAST_WRITE,
        last_target_temperature=21.0,
        pid_last_time=_NOW - 300.0,
        pid_last_meas=21.0 - last_percent / 10.0,
    )
    for name, value in overrides.items():
        setattr(state, name, value)
    return state


def _cycle(params: PIDParams, state: PIDState, *, wanted: float, target: float = 21.0):
    """Run one cycle whose unheld output is ``wanted`` percent."""
    return compute_pid(
        inp_target_temperature=target,
        inp_room_temperature=target - wanted / 10.0,
        inp_trv_temperature=20.0,
        inp_temperature_slope_K_per_min=0.0,
        key="bt:climate.trv",
        params=params,
        state=state,
        now=_NOW,
    )


class TestHoldsSmallChanges:
    """A change smaller than the delta keeps the opening last sent."""

    def test_change_below_delta_is_held(self):
        """Three points against a five-point delta keep 40 %."""
        percent, debug, state = _cycle(_params(), _state(), wanted=43.0)
        assert percent == 40
        assert debug["held_by_delta"] is True
        assert state.last_output_change_ts == _LAST_WRITE

    def test_change_at_delta_is_sent(self):
        """Five points against a five-point delta are sent."""
        percent, debug, state = _cycle(_params(), _state(), wanted=45.0)
        assert percent == 45
        assert debug["held_by_delta"] is False
        assert state.last_output_change_ts == _NOW

    def test_change_under_one_point_follows_rounding(self):
        """Less than a whole percent is no change to hold or send."""
        percent, debug, state = _cycle(_params(), _state(), wanted=40.3)
        assert percent == 40
        assert debug["held_by_delta"] is False
        assert state.last_output_change_ts == _LAST_WRITE

    def test_default_delta_sends_every_whole_percent(self):
        """The default delta of one point holds nothing."""
        percent, debug, _ = _cycle(
            _params(min_write_delta_percent=1.0), _state(), wanted=42.0
        )
        assert percent == 42
        assert debug["held_by_delta"] is False


class TestSendsAtOnce:
    """Some changes bypass the delta."""

    def test_target_change_is_sent(self):
        """A new target sends the opening it calls for."""
        percent, _, _ = _cycle(_params(), _state(), wanted=43.0, target=22.0)
        assert percent == 43

    def test_big_change_is_sent(self):
        """A change beyond the big-change threshold is sent."""
        percent, _, _ = _cycle(
            _params(min_write_delta_percent=50.0), _state(), wanted=80.0
        )
        assert percent == 80

    def test_closing_fully_is_sent(self):
        """A move to 0 % is sent however small it is."""
        percent, _, _ = _cycle(_params(), _state(last_percent=3.0), wanted=0.0)
        assert percent == 0

    def test_opening_fully_is_sent(self):
        """A move to 100 % is sent however small it is."""
        percent, _, _ = _cycle(_params(), _state(last_percent=97.0), wanted=100.0)
        assert percent == 100

    def test_first_cycle_is_sent(self):
        """Without a previous write the first opening goes out."""
        percent, _, _ = _cycle(
            _params(), _state(last_output_change_ts=0.0), wanted=43.0
        )
        assert percent == 43


class TestMaxWriteAge:
    """An old enough difference is sent below the delta."""

    def test_difference_older_than_max_age_is_sent(self):
        """After the age limit a three-point difference goes out."""
        percent, _, _ = _cycle(
            _params(max_write_age_s=_NOW - _LAST_WRITE), _state(), wanted=43.0
        )
        assert percent == 43

    def test_difference_younger_than_max_age_is_held(self):
        """Before the age limit the difference stays held."""
        percent, _, _ = _cycle(
            _params(max_write_age_s=_NOW - _LAST_WRITE + 1.0), _state(), wanted=43.0
        )
        assert percent == 40

    def test_age_only_counts_written_changes(self):
        """A sub-percent move does not restart the age of the last write."""
        _, _, state = _cycle(
            _params(min_write_delta_percent=1.0, max_write_age_s=3600.0),
            _state(),
            wanted=40.3,
        )
        assert state.last_output_change_ts == _LAST_WRITE


class TestIntegralWhileHeld:
    """What the integral does while a change is held."""

    def test_integral_keeps_integrating_by_default(self):
        """Without tracking the integral moves by ki * e * dt."""
        params = _params(ki=0.001)
        _, _, state = _cycle(params, _state(pid_integral=0.0), wanted=43.0)
        assert state.pid_integral == pytest.approx(0.001 * 4.3 * 300.0)

    def test_tracking_pulls_the_integral_onto_the_sent_value(self):
        """With tracking P + I + D equals the opening last sent."""
        params = _params(ki=0.001, track_sent_value=True)
        _, debug, state = _cycle(params, _state(pid_integral=0.0), wanted=43.0)
        p_term, d_term = debug["p"], debug["d"]
        assert debug["held_by_delta"] is True
        assert p_term is not None
        assert d_term is not None
        assert state.pid_integral + p_term + d_term == pytest.approx(40.0, abs=0.01)
