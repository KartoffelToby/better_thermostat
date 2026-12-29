"""The kernel keeps the valve quiet only while the Sleep preset heats the room."""

from dataclasses import replace
import json

import pytest

from custom_components.better_thermostat.core.decide import decide
from custom_components.better_thermostat.core.fsm.control_mode import (
    ControlMode,
    ControlModeState,
)
from custom_components.better_thermostat.core.fsm.maintenance import MaintenanceRunning
from custom_components.better_thermostat.core.fsm.mode import ModeState
from custom_components.better_thermostat.core.fsm.quiet_valve import ValveCorrection
from custom_components.better_thermostat.core.fsm.window import WindowPhase, WindowState
from custom_components.better_thermostat.core.recorder import (
    FlightRecorder,
    replay,
    snapshot_from_dict,
    state_from_dict,
)
from custom_components.better_thermostat.core.snapshot import HvacMode, Preset
from tests.factories import make_snapshot, make_state

HOUR = 3600.0


def _sleeping(**overrides):
    return make_snapshot(
        **{
            "preset_mode": Preset.SLEEP,
            "sleep_valve_tolerance_kelvin": 1.0,
            "heat_target_temperature": 18.0,
            "room_temperature": 18.0,
        }
        | overrides
    )


def test_sleep_holds_one_setting_over_the_cycles():
    """The setting of the first cycle stands while the room stays close."""
    snapshot = _sleeping()
    _, first = decide(snapshot, make_state())
    _, second = decide(
        replace(snapshot, now_monotonic=1000.0 + 5 * HOUR, room_temperature=17.2), first
    )

    assert first.quiet_valve is not None
    assert first.quiet_valve.set_at == snapshot.now
    assert second.quiet_valve == first.quiet_valve


def test_a_cold_room_is_set_again():
    """The kernel hands the room and the tolerance to the region."""
    snapshot = _sleeping()
    _, first = decide(snapshot, make_state())
    _, second = decide(
        replace(snapshot, now_monotonic=1000.0 + HOUR, room_temperature=16.5), first
    )

    assert second.quiet_valve is not None
    assert second.quiet_valve.correction is ValveCorrection.OPEN


@pytest.mark.parametrize(
    "preset", [None, *(preset for preset in Preset if preset != Preset.SLEEP)]
)
def test_only_sleep_is_quiet(preset):
    """Every other preset is controlled as before."""
    _, state = decide(_sleeping(preset_mode=preset), make_state())

    assert state.quiet_valve is None


@pytest.mark.parametrize(
    ("snapshot", "state"),
    [
        ({"sleep_valve_tolerance_kelvin": 0.0}, {}),
        ({"call_for_heat": False}, {}),
        ({"devices_released": True}, {}),
        ({}, {"mode": ModeState(hvac_mode=HvacMode.OFF)}),
        ({}, {"window": WindowState(phase=WindowPhase.OPEN)}),
        ({}, {"control_mode": ControlModeState(mode=ControlMode.HOLD)}),
        ({}, {"control_mode": ControlModeState(mode=ControlMode.SENSOR_FALLBACK)}),
        (
            {},
            {
                "maintenance": MaintenanceRunning(
                    running_since=990.0, next_due=make_snapshot().now
                )
            },
        ),
    ],
    ids=[
        "tolerance_zero",
        "no_call_for_heat",
        "released",
        "off",
        "window",
        "hold_rung",
        "sensor_fallback",
        "maintenance",
    ],
)
def test_what_moves_the_valve_ends_the_quiet(snapshot, state):
    """The next cycle that heats starts with a setting of its own."""
    _, quiet = decide(_sleeping(), make_state())
    assert quiet.quiet_valve is not None

    _, after = decide(_sleeping(**snapshot), replace(quiet, **state))

    assert after.quiet_valve is None


def _exported(state):
    recorder = FlightRecorder()
    snapshot = _sleeping()
    desired, _ = decide(snapshot, state)
    recorder.record(snapshot, state, desired)
    (entry,) = json.loads(json.dumps(recorder.export()))
    return entry


@pytest.mark.parametrize("room", [None, 18.0, 16.0], ids=["none", "start", "again"])
def test_the_region_survives_the_export(room):
    """A maintainer reading the download sees what the valve rests on."""
    state = make_state()
    if room is not None:
        _, state = decide(_sleeping(), state)
        _, state = decide(
            _sleeping(room_temperature=room, now_monotonic=1000.0 + HOUR), state
        )
    entry = _exported(state)

    assert state_from_dict(entry["state"]).quiet_valve == state.quiet_valve
    assert snapshot_from_dict(entry["snapshot"]) == _sleeping()
    matches, _ = replay(entry)
    assert matches


def test_an_export_from_before_the_region_replays_without_it():
    """A download of an earlier version carries neither the region nor the setting."""
    entry = _exported(make_state())
    del entry["state"]["quiet_valve"]
    del entry["snapshot"]["sleep_valve_tolerance_kelvin"]

    assert state_from_dict(entry["state"]).quiet_valve is None
    assert snapshot_from_dict(entry["snapshot"]).sleep_valve_tolerance_kelvin == 0.0
    matches, _ = replay(entry)
    assert matches


def test_a_quiet_valve_without_a_time_is_refused():
    """A setting has a time by construction, so an export without one is broken."""
    _, state = decide(_sleeping(), make_state())
    entry = _exported(state)
    entry["state"]["quiet_valve"]["set_at"] = None

    with pytest.raises(ValueError, match="set_at"):
        state_from_dict(entry["state"])
