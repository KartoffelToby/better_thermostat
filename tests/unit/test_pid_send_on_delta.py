"""Send-on-delta in the PID output stage.

Once the hold time has passed, a new opening is sent only when it moves at
least ``min_write_delta_percent`` away from the opening last sent. The
first cycle and a move to fully closed or to the maximum opening are not
held by the delta; a change of target and a big change pass the hold time
as well.
"""

from __future__ import annotations

import pytest

from custom_components.better_thermostat.utils.calibration.pid import (
    DEFAULT_PID_MIN_WRITE_DELTA_PERCENT,
    PIDParams,
    PIDState,
    compute_pid,
)

_NOW = 10_000.0
_LAST_WRITE = 9_000.0


def _params(**overrides: float) -> PIDParams:
    """Return a P-only controller whose output is ``10 * error``."""
    params = PIDParams(kp=10.0, ki=0.0, kd=0.0, min_hold_time_s=0.0)
    params.min_write_delta_percent = 5.0
    for name, value in overrides.items():
        setattr(params, name, value)
    return params


def _state(last_percent: float = 40.0, **overrides: float) -> PIDState:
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


def _cycle(
    params: PIDParams,
    state: PIDState,
    *,
    wanted: float,
    target: float = 21.0,
    max_opening: float = 100.0,
):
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
        max_opening_percent=max_opening,
    )


def test_the_default_delta_is_three_points():
    """A controller built with the defaults sends from three points on."""
    assert PIDParams().min_write_delta_percent == DEFAULT_PID_MIN_WRITE_DELTA_PERCENT
    assert DEFAULT_PID_MIN_WRITE_DELTA_PERCENT == 3.0


class TestHoldsSmallChanges:
    """A change smaller than the delta keeps the opening last sent."""

    def test_change_below_delta_is_held(self):
        """Three points against a five-point delta keep 40 %."""
        percent, debug, state = _cycle(_params(), _state(), wanted=43.0)
        assert percent == 40
        assert debug["held_by_delta"] is True
        assert state.last_percent == 40
        assert state.last_output_change_ts == _LAST_WRITE

    def test_change_at_delta_is_sent(self):
        """Five points against a five-point delta are sent."""
        percent, debug, state = _cycle(_params(), _state(), wanted=45.0)
        assert percent == 45
        assert debug["held_by_delta"] is False
        assert state.last_output_change_ts == _NOW

    def test_a_held_change_is_measured_against_the_value_sent(self):
        """Small steps add up against the opening last sent, not the last wish."""
        params = _params()
        state = _state()
        for wanted in (42.0, 44.0):
            percent, _, state = _cycle(params, state, wanted=wanted)
            assert percent == 40
        percent, _, _ = _cycle(params, state, wanted=46.0)
        assert percent == 46

    def test_change_under_one_point_follows_rounding(self):
        """Less than a whole percent is no change to hold or send."""
        percent, debug, state = _cycle(_params(), _state(), wanted=40.3)
        assert percent == 40
        assert debug["held_by_delta"] is False
        assert state.last_output_change_ts == _LAST_WRITE

    def test_a_delta_of_one_point_holds_nothing(self):
        """With one point every whole-percent change goes out."""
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

    def test_reaching_the_maximum_opening_is_sent(self):
        """A move up to a TRV's lower maximum opening is sent."""
        percent, _, _ = _cycle(
            _params(), _state(last_percent=78.0), wanted=95.0, max_opening=80.0
        )
        assert percent == 80

    def test_a_lowered_maximum_opening_is_sent(self):
        """A maximum opening lowered just below the opening sent caps it at once."""
        percent, _, _ = _cycle(
            _params(), _state(last_percent=60.0), wanted=95.0, max_opening=58.0
        )
        assert percent == 58

    def test_an_opening_sent_above_a_lowered_maximum_is_not_held(self):
        """A small change below a maximum lowered under the opening sent goes out."""
        percent, debug, _ = _cycle(
            _params(), _state(last_percent=59.0), wanted=57.4, max_opening=58.0
        )
        assert percent == 57
        assert debug["held_by_delta"] is False

    def test_first_cycle_is_sent(self):
        """Without a previous write the first opening goes out."""
        percent, _, _ = _cycle(
            _params(), _state(last_output_change_ts=0.0), wanted=43.0
        )
        assert percent == 43


class TestWhileHeld:
    """What the controller does while a change is held."""

    def test_integral_keeps_integrating(self):
        """The integral moves by ki * e * dt although the opening stays."""
        params = _params(ki=0.001)
        _, debug, state = _cycle(params, _state(pid_integral=0.0), wanted=43.0)
        assert debug["held_by_delta"] is True
        assert state.pid_integral == pytest.approx(0.001 * 4.3 * 300.0)

    def test_the_hold_time_counts_from_the_last_change_sent(self):
        """A held change does not restart the hold time."""
        params = _params(min_hold_time_s=600.0)
        _, _, state = _cycle(params, _state(), wanted=43.0)
        assert state.last_output_change_ts == _LAST_WRITE

    def test_a_cycle_within_the_hold_time_is_not_reported_as_held_by_delta(self):
        """The hold time decides first; the delta is not asked then."""
        params = _params(min_hold_time_s=_NOW - _LAST_WRITE + 1.0)
        percent, debug, _ = _cycle(params, _state(), wanted=43.0)
        assert percent == 40
        assert debug["held_by_delta"] is False

    def test_closing_fully_waits_for_the_hold_time(self):
        """A move to 0 % within the hold time waits like any other small change."""
        params = _params(min_hold_time_s=_NOW - _LAST_WRITE + 1.0)
        percent, _, _ = _cycle(params, _state(last_percent=3.0), wanted=0.0)
        assert percent == 3
