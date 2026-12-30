"""The thermostat keeps the learned night setback in its stored state.

A control cycle that changes what the store keeps of the region hands it to
the StateManager and schedules a save. Loading the stored state puts the
region back into the kernel state.
"""

from __future__ import annotations

from datetime import datetime, time
from unittest.mock import MagicMock, patch
from zoneinfo import ZoneInfo

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.fsm.night_setback import (
    NightSetbackState,
    SetbackWindow,
    SupplyEpisode,
)
from custom_components.better_thermostat.utils.controlling import compute_control_cycle
from custom_components.better_thermostat.utils.state_manager import StateManager
from tests.factories import ThermostatStandIn, make_snapshot, make_state

_CONTROLLING = "custom_components.better_thermostat.utils.controlling"
BERLIN = ZoneInfo("Europe/Berlin")
EPISODE_START = datetime(2026, 12, 3, 3, 0, tzinfo=BERLIN)
EPISODE_END = datetime(2026, 12, 3, 6, 10, tzinfo=BERLIN)


def _room_in_an_episode() -> ThermostatStandIn:
    """A stand-in whose cycle runs the real kernel at the episode's end."""
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.hass = MagicMock()
    bt.state_mgr = MagicMock()
    bt.learning_held = False
    bt.heating_blocked_by = None
    bt.real_trvs = dict[str, object]()
    bt.kernel_state = make_state(
        anomaly_detection=True,
        night_setback=NightSetbackState(active_episode_start=EPISODE_START),
    )
    return bt


def _cycle(bt: ThermostatStandIn) -> None:
    snapshot = make_snapshot(now=EPISODE_END, now_monotonic=12400.0)
    with patch(f"{_CONTROLLING}.build_snapshot", lambda _bt: snapshot):
        compute_control_cycle(bt)


def test_a_cycle_that_closes_a_supply_episode_records_the_region_and_saves():
    bt = _room_in_an_episode()

    _cycle(bt)

    region = bt.kernel_state.night_setback
    assert region.episodes == (SupplyEpisode(start=EPISODE_START, end=EPISODE_END),)
    bt.state_mgr.record_night_setback.assert_called_once_with(region)
    bt.schedule_save_state.assert_called_once_with()


def test_a_cycle_that_keeps_the_stored_part_of_the_region_saves_nothing():
    bt = _room_in_an_episode()
    bt.kernel_state = make_state(anomaly_detection=True)

    _cycle(bt)

    bt.state_mgr.record_night_setback.assert_not_called()
    bt.schedule_save_state.assert_not_called()


def test_the_state_manager_holds_the_recorded_region_and_marks_it_for_saving():
    region = NightSetbackState(
        window=SetbackWindow(
            start=time(2, 55), end=time(6, 32), last_confirmed=EPISODE_END
        )
    )
    manager = StateManager(MagicMock(), "night_setback_entry")
    assert not manager.dirty

    manager.record_night_setback(region)

    assert manager.night_setback == region
    assert manager.dirty


def test_loading_the_stored_state_puts_the_night_setback_back_into_the_kernel():
    region = NightSetbackState(
        window=SetbackWindow(
            start=time(2, 55), end=time(6, 32), last_confirmed=EPISODE_END
        ),
        episodes=(SupplyEpisode(start=EPISODE_START, end=EPISODE_END),),
    )
    bt = ThermostatStandIn()
    bt.state_loaded = True
    bt.state_mgr = MagicMock()
    bt.state_mgr.night_setback = region
    bt.kernel_state = make_state(anomaly_detection=True)

    BetterThermostat._restore_night_setback(bt)

    assert bt.kernel_state == make_state(anomaly_detection=True, night_setback=region)


def test_without_a_loaded_store_the_kernel_keeps_nothing_learned():
    bt = ThermostatStandIn()
    bt.state_loaded = False
    bt.state_mgr = MagicMock()
    bt.kernel_state = make_state(anomaly_detection=True)

    BetterThermostat._restore_night_setback(bt)

    assert bt.kernel_state.night_setback == NightSetbackState()
