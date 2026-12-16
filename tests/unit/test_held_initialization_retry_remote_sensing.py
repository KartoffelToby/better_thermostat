"""A change of a TRV's remote-sensing sensor releases a held initialisation.

A late TRV whose offset reset could not be sent is held out of control. Once
the TRV regulates on a remote sensor bound to it, or its remote-sensing
sensor can no longer rule that out, the offset is the user's and no reset
is owed. The remote-sensing sensor is therefore one of the entities the TRV
is held back on: its change counts for every look, and starts one.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from typing import NamedTuple
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import (
    STATE_OFF,
    STATE_ON,
    STATE_UNAVAILABLE,
    UnitOfTemperature,
)
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils.const import CalibrationOutput
from custom_components.better_thermostat.utils.helpers import (
    REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
)
from tests.factories import (
    ThermostatStandIn,
    make_entity_registry,
    make_registry_entry,
    trv_record,
)

_CLIMATE = "custom_components.better_thermostat.climate"

LATE_TRV = "climate.late_trv"
OFFSET = "number.late_trv_temperature_offset"
REMOTE_SENSING = "binary_sensor.late_trv_remote_sensing"
TRV_DEVICE = "late-trv-device"
HELD_BACK_AT = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def _registry():
    """A Matter TRV with its offset number and its remote-sensing sensor."""
    return make_entity_registry(
        make_registry_entry(LATE_TRV, platform="matter", device_id=TRV_DEVICE),
        make_registry_entry(OFFSET, platform="matter", device_id=TRV_DEVICE),
        make_registry_entry(
            REMOTE_SENSING,
            platform="matter",
            device_id=TRV_DEVICE,
            translation_key=REMOTE_SENSING_LOCAL_TEMPERATURE_KEY,
        ),
    )


def _states_with_the_offset_gone() -> dict[str, State]:
    """The TRV is back on its own sensor and its offset entity is not."""
    return {
        LATE_TRV: State(
            LATE_TRV,
            "heat",
            {"min_temp": 5.0, "max_temp": 30.0, "temperature": 21.0},
            last_updated=HELD_BACK_AT,
        ),
        OFFSET: State(OFFSET, STATE_UNAVAILABLE, last_updated=HELD_BACK_AT),
        REMOTE_SENSING: State(REMOTE_SENSING, STATE_OFF, last_updated=HELD_BACK_AT),
    }


def _room_with_a_late_trv(
    states: dict[str, State],
) -> tuple[ThermostatStandIn, list[asyncio.Task[None]]]:
    """A running room whose one TRV, calibrated through its offset, is late.

    The look, the setup and the default tweak run for real, and a look
    handed over as a background task starts at once, as Home Assistant
    starts it. The list holds every look started that way.
    """
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.is_removed = False
    bt.in_maintenance = False
    bt._trvs_initializing = set()
    bt.window_sensor_entity_id = None
    bt.door_sensor_entity_id = None
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.side_effect = states.get
    bt.hass.services.async_call = AsyncMock()
    bt.real_trvs = {
        LATE_TRV: trv_record(
            entity_id=LATE_TRV,
            calibration=CalibrationOutput.LOCAL_BASED,
            local_temperature_calibration_entity=OFFSET,
            awaiting_initialization=True,
        )
    }
    bt.all_entities = dict.fromkeys(bt.real_trvs)
    bt._configured_temperature_step = None
    bt.bt_target_temperature_step = None
    bt._initialize_trvs = lambda entity_ids=None: BetterThermostat._initialize_trvs(
        bt, entity_ids
    )
    bt._initialize_arrived_trvs = lambda: BetterThermostat._initialize_arrived_trvs(bt)
    looks_started = list[asyncio.Task[None]]()

    def start_at_once(coro, *, name):
        task = asyncio.Task(
            coro, loop=asyncio.get_running_loop(), eager_start=True, name=name
        )
        looks_started.append(task)
        return task

    bt._spawn_owned = MagicMock(side_effect=start_at_once)
    return bt, looks_started


class _HeldRoom(NamedTuple):
    bt: ThermostatStandIn
    states: dict[str, State]
    watch: MagicMock
    looks_started: list[asyncio.Task[None]]


@pytest.fixture
def held_room():
    """Yield the room with its states, the watch tracker and the looks started."""
    states = _states_with_the_offset_gone()
    bt, looks_started = _room_with_a_late_trv(states)
    with (
        patch(f"{_CLIMATE}.init", autospec=True),
        patch(f"{_CLIMATE}.get_calibration_offset", autospec=True, return_value=0.0),
        patch(
            f"{_CLIMATE}.get_min_calibration_offset", autospec=True, return_value=-5.0
        ),
        patch(
            f"{_CLIMATE}.get_max_calibration_offset", autospec=True, return_value=5.0
        ),
        patch(
            f"{_CLIMATE}.get_calibration_offset_step", autospec=True, return_value=0.5
        ),
        patch.object(er, "async_get", return_value=_registry()),
        patch(f"{_CLIMATE}.request_control_cycle"),
        patch(f"{_CLIMATE}.async_track_state_change_event") as watch,
    ):
        yield _HeldRoom(bt, states, watch, looks_started)


async def _hold_back(bt) -> None:
    await BetterThermostat._initialize_arrived_trvs(bt)
    trv = bt.real_trvs[LATE_TRV]
    assert trv.awaiting_initialization is True
    assert trv.failed_initialization_attempts == 1


async def _report(room: _HeldRoom, state: State | None, entity_id: str) -> None:
    """Hand a state change to the watch, if the watch is on that entity."""
    watched, listener = room.watch.call_args.args[1:3]
    if entity_id in watched:
        listener(MagicMock(data={"entity_id": entity_id, "new_state": state}))
    while pending := [look for look in room.looks_started if not look.done()]:
        await asyncio.gather(*pending)


async def test_the_remote_sensing_sensor_is_one_the_trv_is_held_back_on(held_room):
    """The record and the watch name the sensor next to the TRV and the offset."""
    bt, watch = held_room.bt, held_room.watch

    await _hold_back(bt)

    assert bt.real_trvs[LATE_TRV].initialization_held_back_on == (
        (LATE_TRV, HELD_BACK_AT),
        (OFFSET, HELD_BACK_AT),
        (REMOTE_SENSING, HELD_BACK_AT),
    )
    assert watch.call_args.args[1] == [OFFSET, REMOTE_SENSING]


@pytest.mark.parametrize(
    "sensing", [STATE_ON, STATE_UNAVAILABLE], ids=["bound", "cannot_rule_it_out"]
)
async def test_a_change_of_the_sensor_sets_the_held_trv_up(held_room, sensing):
    """The TRV joins the room although its offset entity is still gone.

    Neither the TRV nor its offset reports. The sensor's change alone
    starts the look, and the tweak leaves the offset as the user set it.
    """
    bt, states = held_room.bt, held_room.states
    await _hold_back(bt)
    states[REMOTE_SENSING] = State(
        REMOTE_SENSING, sensing, last_updated=HELD_BACK_AT + timedelta(seconds=5)
    )

    await _report(held_room, states[REMOTE_SENSING], REMOTE_SENSING)

    trv = bt.real_trvs[LATE_TRV]
    assert trv.awaiting_initialization is False
    assert trv.failed_initialization_attempts == 0
    bt.hass.services.async_call.assert_not_awaited()


async def test_a_look_from_elsewhere_tries_the_trv_once_the_sensor_changed(held_room):
    """Any look reads the sensor's change, as it reads the TRV's and the offset's."""
    bt, states = held_room.bt, held_room.states
    await _hold_back(bt)

    await BetterThermostat._initialize_arrived_trvs(bt)
    assert bt.real_trvs[LATE_TRV].awaiting_initialization is True
    assert bt.real_trvs[LATE_TRV].failed_initialization_attempts == 1

    states[REMOTE_SENSING] = State(
        REMOTE_SENSING, STATE_ON, last_updated=HELD_BACK_AT + timedelta(seconds=5)
    )
    await BetterThermostat._initialize_arrived_trvs(bt)

    assert bt.real_trvs[LATE_TRV].awaiting_initialization is False


async def test_a_sensor_that_loses_its_state_starts_no_look(held_room):
    """A sensor removed from Home Assistant says nothing about the TRV."""
    bt = held_room.bt
    await _hold_back(bt)

    await _report(held_room, None, REMOTE_SENSING)

    assert held_room.looks_started == []
    assert bt.real_trvs[LATE_TRV].stop_offset_return_watch is not None


async def test_an_offset_report_that_is_unavailable_still_starts_no_look(held_room):
    """Watching the sensor leaves the rule for the offset entity as it was."""
    bt = held_room.bt
    await _hold_back(bt)

    await _report(held_room, held_room.states[OFFSET], OFFSET)

    assert held_room.looks_started == []
    assert bt.real_trvs[LATE_TRV].stop_offset_return_watch is not None
