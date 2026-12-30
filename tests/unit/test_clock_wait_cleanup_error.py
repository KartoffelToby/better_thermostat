"""A cleanup that raises does not leave the change wait's own timer running.

The wait ends its subscriptions and then the deadline it made for itself.
A notification source whose unsubscribe raises must not keep that timer
scheduled until its original deadline; a deadline the caller shares stays
the caller's to end.
"""

from unittest.mock import MagicMock, patch

from homeassistant.const import EVENT_STATE_CHANGED
import pytest

from custom_components.better_thermostat.utils import clock
from custom_components.better_thermostat.utils.clock import HaDeadline, wait_for_change


def _notifies_at_once_and_fails_to_unsubscribe(listener):
    listener()

    def _unsubscribe():
        raise RuntimeError("cleanup failed")

    return _unsubscribe


async def test_a_failing_unsubscribe_still_ends_the_waits_own_timer(hass):
    """The wait cancels the timer it started and hands the cleanup error on."""
    cancel_timer = MagicMock()

    with (
        patch.object(clock, "async_call_later", return_value=cancel_timer),
        pytest.raises(RuntimeError, match="cleanup failed"),
    ):
        await wait_for_change(
            hass, (), 10, subscribe=_notifies_at_once_and_fails_to_unsubscribe
        )

    cancel_timer.assert_called_once_with()


async def test_a_failing_unsubscribe_leaves_a_shared_deadline_armed(hass):
    """A deadline the caller shares across its waits is not ended by one wait."""
    cancel_timer = MagicMock()

    with patch.object(clock, "async_call_later", return_value=cancel_timer):
        deadline = HaDeadline(hass, 10)
        with pytest.raises(RuntimeError, match="cleanup failed"):
            await wait_for_change(
                hass, (), deadline, subscribe=_notifies_at_once_and_fails_to_unsubscribe
            )

    cancel_timer.assert_not_called()


async def test_a_failing_unsubscribe_still_ends_the_other_subscriptions(hass):
    """The state listener set up before the failing source is removed all the same."""
    listeners_before = hass.bus.async_listeners().get(EVENT_STATE_CHANGED, 0)

    with pytest.raises(RuntimeError, match="cleanup failed"):
        await wait_for_change(
            hass,
            ("climate.trv",),
            10,
            subscribe=_notifies_at_once_and_fails_to_unsubscribe,
        )

    assert hass.bus.async_listeners().get(EVENT_STATE_CHANGED, 0) == listeners_before
