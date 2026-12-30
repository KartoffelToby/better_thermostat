"""A retry that fires while a clean cycle runs does not end the run.

A cycle the write budget defers writes nothing and reports clean. When the
run's retry fires while such a cycle is still running, the cycle has still not
tried the refused write again, so the run goes on: the next refusal is paced
from the run's pause and logged as a single line, not with a new traceback.
"""

import asyncio
import logging

from homeassistant.exceptions import ServiceValidationError
import pytest

from tests.unit.controlling.test_failed_cycle_backoff import (
    _CTRL,
    _REAL_SLEEP,
    _make_self,
    _Queue,
)


@pytest.mark.asyncio
async def test_a_clean_cycle_the_retry_fires_during_keeps_the_run(caplog):
    """The retry's own cycle continues the run that the retry belongs to."""
    entity = _make_self()
    caplog.set_level(logging.DEBUG, logger=_CTRL)
    rounds: list[int] = []
    queue: _Queue

    async def control_trv(_entity, _entity_id, cycle=None):
        rounds.append(len(rounds))
        if len(rounds) != 2:
            raise ServiceValidationError("out of range")
        queue.sleep.release()
        while entity.control_queue_task.empty():
            await _REAL_SLEEP(0)
        return True

    queue = _Queue(entity, None, control_trv=control_trv)
    async with queue:
        queue.sleep.hold = True
        while not rounds:
            await _REAL_SLEEP(0)
        for _ in range(5):
            await _REAL_SLEEP(0)
        queue.request()
        loop = asyncio.get_running_loop()
        deadline = loop.time() + 5
        while len(rounds) < 3 and loop.time() < deadline:
            await _REAL_SLEEP(0)
        for _ in range(5):
            await _REAL_SLEEP(0)

    assert queue.sleep.waits[:2] == [2.0, 4.0]
    tracebacks = [r for r in caplog.records if r.name == _CTRL and r.exc_info]
    assert len(tracebacks) == 1
