"""Shared fixtures for the unit layer."""

from __future__ import annotations

import asyncio
from collections.abc import Callable
from datetime import datetime
from unittest.mock import patch

from homeassistant.const import EVENT_STATE_CHANGED
from homeassistant.core import Event, EventStateChangedData, HomeAssistant
from homeassistant.helpers import event as ha_event
from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.utils import clock

# Wall-clock seconds per second the code under test asks to sleep.
SLEEP_SCALE = 0.001


@pytest.fixture(autouse=True)
def _scaled_sleeps():
    """Run asyncio sleeps at a thousandth of their requested length.

    The control path waits real intervals: a settle pause after each TRV
    write and one-second polls while a written mode or setpoint is
    confirmed. Scaling every delay by the same factor keeps the order in
    which concurrent sleepers wake, which the lock tests depend on, and a
    zero delay still yields to the event loop exactly once. A test that
    patches ``asyncio.sleep`` itself replaces this for its own scope.
    """
    real_sleep = asyncio.sleep

    async def scaled(delay, result=None):
        return await real_sleep(delay * SLEEP_SCALE if delay > 0 else 0, result)

    with patch("asyncio.sleep", new=scaled):
        yield


@pytest.fixture(autouse=True)
def _scaled_ha_waits():
    """Run Home Assistant timer and report waits against a mocked hass.

    A mocked ``hass`` runs no timer and fires no state event, so the waits
    in ``utils/clock.py`` would never end. Against one, a timer fires after
    the same thousandth of its delay as ``_scaled_sleeps``, and every watched
    entity reports its mocked state once per scaled second, as the
    confirmation loops used to read it once per second. An entity without
    a state stays silent. A real ``hass``
    keeps Home Assistant's own timer and events.
    """

    def scaled_call_later(hass, delay, action: Callable[[datetime], None]):
        if isinstance(hass, HomeAssistant):
            return ha_event.async_call_later(hass, delay, action)
        handle = asyncio.get_running_loop().call_later(
            max(delay, 0) * SLEEP_SCALE, lambda: action(dt_util.utcnow())
        )
        return handle.cancel

    def polled_reports(hass, entity_ids, action):
        if isinstance(hass, HomeAssistant):
            return ha_event.async_track_state_change_event(hass, entity_ids, action)
        loop = asyncio.get_running_loop()
        handle: asyncio.TimerHandle | None = None

        def _report() -> None:
            nonlocal handle
            for entity_id in entity_ids:
                reported = hass.states.get(entity_id)
                if reported is None:
                    continue
                action(
                    Event(
                        EVENT_STATE_CHANGED,
                        EventStateChangedData(
                            entity_id=entity_id, old_state=None, new_state=reported
                        ),
                    )
                )
            handle = loop.call_later(SLEEP_SCALE, _report)

        handle = loop.call_later(SLEEP_SCALE, _report)

        def _cancel_the_latest_report() -> None:
            handle.cancel()

        return _cancel_the_latest_report

    with (
        patch.object(clock, "async_call_later", new=scaled_call_later),
        patch.object(clock, "async_track_state_change_event", new=polled_reports),
    ):
        yield
