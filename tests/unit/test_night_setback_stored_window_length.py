"""Example at the stored runtime state: a window the region cannot learn is not kept.

The region learns no window longer than 12 hours and none without length. A
stored window of that shape was written by something else, so it loads as
nothing learned, and the region learns again.
"""

from __future__ import annotations

from datetime import timedelta

from homeassistant.util import dt as dt_util
import pytest

from custom_components.better_thermostat.core.fsm.night_setback import NightSetbackState
from custom_components.better_thermostat.utils.state_manager import _deserialize


def _stored(start: str, end: str) -> dict[str, object]:
    return {
        "version": 1,
        "night_setback": {
            "window": {
                "start": start,
                "end": end,
                "last_confirmed": (dt_util.now() - timedelta(days=1)).isoformat(),
            },
            "episodes": [],
        },
    }


@pytest.mark.parametrize(
    ("start", "end"),
    [("18:00:00", "06:01:00"), ("02:00:00", "23:00:00"), ("02:55:00", "02:55:00")],
    ids=["12h01m-across-midnight", "21h", "start-equals-end"],
)
def test_a_window_longer_than_12_hours_or_without_length_loads_nothing_learned(
    start: str, end: str
):
    poisoned: list[str] = []

    state = _deserialize(_stored(start, end), poisoned=poisoned)

    assert state.night_setback == NightSetbackState()
    assert poisoned == ["night_setback"]


@pytest.mark.parametrize(
    ("start", "end"), [("18:00:00", "06:00:00"), ("02:55:00", "02:56:00")]
)
def test_a_window_of_one_minute_to_12_hours_loads_learned(start: str, end: str):
    state = _deserialize(_stored(start, end))

    assert state.night_setback.learned
