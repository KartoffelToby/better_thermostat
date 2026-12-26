"""A refused setpoint is paced the same wherever the monotonic clock started.

The retry of a failed cycle is due at the moment the write budget reopens,
and both are sums on a float clock. On a clock that started near zero, as on
a freshly booted host, the retry can arrive a rounding error before the
budget reopens. The run of failures has to survive that.
"""

import logging

import pytest

from .conftest import wait_for
from .test_refused_writes import _REFUSED_TARGET, _set_target, refusing_room

__all__ = ["refusing_room"]

# Origins of the monotonic clock, in seconds since boot. 97.3 is one on which
# the fifth retry lands just before the write budget reopens.
CLOCK_ORIGINS = [0.1, 97.3, 311.7, 54321.987]


@pytest.mark.parametrize("origin", CLOCK_ORIGINS)
@pytest.mark.parametrize("refusing_room", ["fixed", "numbered"], indirect=True)
async def test_a_refused_setpoint_logs_one_traceback_on_any_clock(
    hass, refusing_room, origin
):
    """One run of refusals carries one traceback, whatever the clock's origin."""
    bt, _trv, log = refusing_room
    log.clock._base = origin
    for trv in bt.real_trvs.values():
        trv.last_write_monotonic = dict.fromkeys(trv.last_write_monotonic, origin)
    await _set_target(hass, _REFUSED_TARGET)

    assert await wait_for(hass, lambda: len(log.rounds) >= 6, timeout_seconds=20.0)

    records = [record for _, record in log.rounds[:6]]
    assert [bool(record.exc_info) for record in records] == [True] + [False] * 5
    assert {record.levelno for record in records[1:]} == {logging.WARNING}
