"""The virtual clock of a timer-driven test counts overlapping waits once.

A control cycle's settle wait runs inside the window of a write watchdog.
A clock that added every wait's full length as it fired would read their
sum, and every write stamp and write-budget calculation taken from it
would be late by the shorter wait.
"""

import asyncio
from dataclasses import dataclass

from homeassistant.core import callback

from custom_components.better_thermostat.utils import clock as clock_module
from custom_components.better_thermostat.utils.clock import wait_for_ha_timer

from .conftest import advance_on_timers


@dataclass
class _Clock:
    t: float = 0.0


async def test_a_wait_inside_a_longer_one_is_not_counted_twice(hass):
    """Two waits started together leave the clock at the later deadline."""
    clock = _Clock(t=100.0)
    fired: list[float] = []

    with advance_on_timers(clock):
        done = asyncio.Event()

        @callback
        def _long(_now):
            fired.append(clock.t)
            done.set()

        @callback
        def _short(_now):
            fired.append(clock.t)

        clock_module.async_call_later(hass, 360.0, _long)
        clock_module.async_call_later(hass, 3.0, _short)
        await done.wait()

    assert fired == [103.0, 460.0]


async def test_waits_that_follow_one_another_add_up(hass):
    """A wait started when another has ended is due its own length later."""
    clock = _Clock()

    with advance_on_timers(clock):
        await wait_for_ha_timer(hass, 3.0)
        await wait_for_ha_timer(hass, 5.0)

    assert clock.t == 8.0


async def test_a_clock_moved_past_a_deadline_is_not_set_back(hass):
    """A wait that fires after the clock has passed its deadline leaves the clock."""
    clock = _Clock()

    with advance_on_timers(clock):
        waiting = hass.async_create_task(wait_for_ha_timer(hass, 3.0))
        await asyncio.sleep(0)
        clock.t = 50.0
        await waiting

    assert clock.t == 50.0
