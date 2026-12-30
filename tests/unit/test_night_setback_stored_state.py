"""Examples at the stored runtime state: the learned night setback survives a restart.

The store keeps the window with its last confirmation and the supply
episodes of the last two days. The episode in progress, and what the last
step did, are not kept: a restart reads them afresh from the room.
"""

from __future__ import annotations

from datetime import datetime, time
import json
from zoneinfo import ZoneInfo

from homeassistant.helpers.json import prepare_save_json
import pytest

from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackChange,
    SetbackWindow,
    SupplyEpisode,
)
from custom_components.better_thermostat.utils.state_manager import (
    RuntimeState,
    _deserialize,
    _serialize,
)

BERLIN = ZoneInfo("Europe/Berlin")

LEARNED = NightSetbackState(
    window=SetbackWindow(
        start=time(2, 55),
        end=time(6, 32),
        last_confirmed=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
    ),
    episodes=(
        SupplyEpisode(
            start=datetime(2026, 12, 1, 4, 2, tzinfo=BERLIN),
            end=datetime(2026, 12, 1, 6, 32, tzinfo=BERLIN),
        ),
        SupplyEpisode(
            start=datetime(2026, 12, 2, 2, 55, tzinfo=BERLIN),
            end=datetime(2026, 12, 2, 6, 10, tzinfo=BERLIN),
        ),
    ),
)


def _through_the_store(state: RuntimeState) -> tuple[RuntimeState, list[str]]:
    """Write *state* as Home Assistant's Store does, and read it back."""
    _, json_data = prepare_save_json(dict(_serialize(state)))
    poisoned: list[str] = []
    return _deserialize(json.loads(json_data), poisoned=poisoned), poisoned


def test_the_window_its_last_confirmation_and_the_episodes_survive_a_round_trip():
    in_progress = NightSetbackState(
        window=LEARNED.window,
        episodes=LEARNED.episodes,
        active_episode_start=datetime(2026, 12, 3, 3, 0, tzinfo=BERLIN),
        explained=True,
        change=SetbackChange.LEARNED,
    )

    restored, poisoned = _through_the_store(RuntimeState(night_setback=in_progress))

    assert poisoned == []
    assert restored.night_setback == LEARNED
    assert restored.night_setback.window is not None
    assert restored.night_setback.window.last_confirmed == datetime(
        2026, 12, 2, 6, 10, tzinfo=BERLIN
    )


def test_a_store_without_the_night_setback_loads_nothing_learned():
    poisoned: list[str] = []

    restored = _deserialize({"version": 1}, poisoned=poisoned)

    assert restored.night_setback == NightSetbackState()
    assert poisoned == []


@pytest.mark.parametrize(
    "stored",
    [
        "learned",
        {"window": {"start": "25:00:00", "end": "06:32:00"}, "episodes": []},
        {
            "window": {
                "start": "02:55:00",
                "end": "06:32:00",
                "last_confirmed": "2026-12-02T06:10:00",
            },
            "episodes": [],
        },
        {"window": None, "episodes": {"start": "2026-12-01T04:02:00+01:00"}},
        {"window": None, "episodes": [{"start": 4, "end": None}]},
        {"window": [], "episodes": []},
    ],
    ids=[
        "not-a-mapping",
        "time-out-of-range",
        "confirmation-without-offset",
        "episodes-not-a-list",
        "episode-not-datetimes",
        "window-not-a-mapping",
    ],
)
def test_a_malformed_night_setback_loads_nothing_learned(stored: object):
    poisoned: list[str] = []

    restored = _deserialize({"version": 1, "night_setback": stored}, poisoned=poisoned)

    assert restored.night_setback == NightSetbackState()
    assert poisoned == ["night_setback"]
