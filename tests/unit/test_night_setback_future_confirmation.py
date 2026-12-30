"""Example at the stored runtime state: a window confirmed in the future is not kept.

A clock that stood ahead when the window was confirmed would keep the window
from being forgotten for as long as it stood ahead. Such a window loads as
nothing learned, and the region learns again.
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.util import dt as dt_util

from custom_components.better_thermostat.core.fsm.night_setback import NightSetbackState
from custom_components.better_thermostat.utils.state_manager import _deserialize


def _stored(last_confirmed: str) -> dict[str, object]:
    return {
        "version": 1,
        "night_setback": {
            "window": {
                "start": "02:55:00",
                "end": "06:32:00",
                "last_confirmed": last_confirmed,
            },
            "episodes": [],
        },
    }


def test_a_window_whose_last_confirmation_lies_in_the_future_loads_nothing_learned():
    tomorrow = (dt_util.now() + timedelta(days=1)).isoformat()

    state = _deserialize(_stored(tomorrow))

    assert state.night_setback == NightSetbackState()


def test_a_window_confirmed_yesterday_loads_learned():
    yesterday = (dt_util.now() - timedelta(days=1)).isoformat()

    state = _deserialize(_stored(yesterday))

    assert state.night_setback.learned
