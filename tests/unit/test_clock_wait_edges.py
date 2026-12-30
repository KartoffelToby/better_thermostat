"""Edges of the change wait in utils/clock.py: deadline races and setup failure."""

import asyncio
from datetime import timedelta
from unittest.mock import MagicMock, patch

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils import clock
from custom_components.better_thermostat.utils.clock import HaDeadline, wait_for_change
from tests.factories import trv_record

ENTITY = "climate.trv"


def _state_listeners(hass) -> int:
    return hass.bus.async_listeners().get(EVENT_STATE_CHANGED, 0)


async def test_a_notice_after_the_deadline_passed_reports_the_deadline(hass):
    """A newer command announced once the deadline has fired does not count.

    The deadline's timer marks it passed before the wait hears of it, so a
    notice arriving in between must not turn the expired wait into a change.
    """
    trv: Trv = trv_record(entity_id=ENTITY)
    with HaDeadline(hass, 10) as deadline:
        waiting = hass.async_create_task(
            wait_for_change(
                hass, (ENTITY,), deadline, subscribe=trv.subscribe_command_moved
            )
        )
        await asyncio.sleep(0)

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        trv.announce_command_moved()
        await hass.async_block_till_done()

    assert waiting.result() is False


async def test_a_report_after_the_deadline_passed_reports_the_deadline(hass):
    """A state report landing once the deadline has fired does not count either."""
    hass.states.async_set(ENTITY, "heat")
    with HaDeadline(hass, 10) as deadline:
        waiting = hass.async_create_task(wait_for_change(hass, (ENTITY,), deadline))
        await asyncio.sleep(0)

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        hass.states.async_set(ENTITY, "off")
        await hass.async_block_till_done()

    assert waiting.result() is False


async def test_a_failing_subscription_leaves_no_listener_and_no_timer(hass):
    """A notification source that raises on subscribe unwinds the wait's setup."""
    listeners_before = _state_listeners(hass)
    cancel_timer = MagicMock()

    def _refuses(_listener):
        raise RuntimeError("subscription refused")

    with (
        patch.object(clock, "async_call_later", return_value=cancel_timer),
        pytest.raises(RuntimeError, match="subscription refused"),
    ):
        await wait_for_change(hass, (ENTITY,), 360, subscribe=_refuses)

    assert _state_listeners(hass) == listeners_before
    cancel_timer.assert_called_once_with()


async def test_a_failing_subscription_leaves_a_shared_deadline_running(hass):
    """The deadline a caller shares across waits stays armed for its next wait."""
    cancel_timer = MagicMock()

    def _refuses(_listener):
        raise RuntimeError("subscription refused")

    with patch.object(clock, "async_call_later", return_value=cancel_timer):
        deadline = HaDeadline(hass, 360)
        with pytest.raises(RuntimeError, match="subscription refused"):
            await wait_for_change(hass, (ENTITY,), deadline, subscribe=_refuses)

    cancel_timer.assert_not_called()
    assert not deadline.passed


async def test_a_wait_on_a_deadline_already_passed_ends_at_once(hass):
    """A watch whose shared deadline has fired gets the deadline straight back."""
    hass.states.async_set(ENTITY, "heat")
    with HaDeadline(hass, 10) as deadline:
        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=11))
        await hass.async_block_till_done()

        assert await wait_for_change(hass, (ENTITY,), deadline) is False
        assert _state_listeners(hass) == 0
