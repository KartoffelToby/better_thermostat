"""A write due the moment its budget reopens goes out.

A follow-up cycle is scheduled for exactly the time a write budget has left.
Both the wait and the check are sums on a float clock, so the cycle can read
the elapsed time a rounding error short of the interval. Deferring the write
then costs another full round: the retry of a refused setpoint counts as a
clean cycle, and the run of failures it belongs to starts over.
"""

import pytest

from custom_components.better_thermostat.utils.controlling import _budget_open

# A clock value on which adding 240 s and subtracting the start again gives
# 239.99999999999994 s.
_LAST_WRITE = 343.3
_INTERVAL = 240.0


def test_the_sum_this_test_stands_on_is_short_of_the_interval():
    assert (_LAST_WRITE + _INTERVAL) - _LAST_WRITE < _INTERVAL


def test_a_write_due_at_the_end_of_the_interval_finds_the_budget_open():
    """The follow-up scheduled for the end of the interval is not deferred again."""
    assert _budget_open(_LAST_WRITE, _LAST_WRITE + _INTERVAL, _INTERVAL) is True


@pytest.mark.parametrize("early_seconds", [0.01, 1.0, 239.0])
def test_a_write_inside_the_interval_waits(early_seconds):
    """A write that is early by more than a rounding error is still spaced."""
    now = _LAST_WRITE + _INTERVAL - early_seconds

    assert _budget_open(_LAST_WRITE, now, _INTERVAL) is False
