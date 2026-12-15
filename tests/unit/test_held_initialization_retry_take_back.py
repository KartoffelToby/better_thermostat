"""Taking a device back tries its held initialisation once without a new report.

A late TRV whose connection dropped during its initial tweak is held out of
control until it reports again. Taking the room's devices back, or the one
TRV, is a request to resume control: the TRVs taken back are tried once
whether or not they have reported since. Every other look keeps waiting for
a report, and a TRV that is unavailable or still released is not written to.
"""

from datetime import UTC, datetime
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.const import STATE_UNAVAILABLE
from homeassistant.core import State
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.utils.retry import CommandCancelledError
from tests.factories import ThermostatStandIn, trv_record

_CLIMATE = "custom_components.better_thermostat.climate"

FIRST_TRV = "climate.first_trv"
SECOND_TRV = "climate.second_trv"
HELD_BACK_AT = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def _room_with_held_trvs() -> tuple[ThermostatStandIn, dict[str, State]]:
    """A running room whose two TRVs each lost the connection in their tweak.

    Both publish the state their failed attempt saw, in the states returned
    with the room. The look runs for real and the setup it starts is
    recorded.
    """
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.startup_running = False
    bt.is_removed = False
    bt.in_maintenance = False
    bt._trvs_initializing = set()
    bt.real_trvs = {
        entity_id: trv_record(
            entity_id=entity_id,
            calibration=None,
            awaiting_initialization=True,
            initialization_held_back_on=((entity_id, HELD_BACK_AT),),
        )
        for entity_id in (FIRST_TRV, SECOND_TRV)
    }
    states = {
        entity_id: State(entity_id, "heat", last_updated=HELD_BACK_AT)
        for entity_id in bt.real_trvs
    }
    bt.hass = MagicMock()
    bt.hass.states.get.side_effect = states.get
    bt.all_entities = dict.fromkeys(bt.real_trvs)
    bt._configured_temperature_step = None
    bt.bt_target_temperature_step = None
    bt.heat_target_temperature = 21.0
    bt.cool_target_temperature = None
    bt._heating_tracker = MagicMock()
    bt._loss_tracker = MagicMock()
    bt._external_temperature_keepalive = AsyncMock()
    bt.control_queue_task = MagicMock()
    bt._initialize_trvs = AsyncMock(return_value=set())
    bt._initialize_arrived_trvs = lambda: BetterThermostat._initialize_arrived_trvs(bt)
    return bt, states


async def _take_back(bt, entity_id: str | None) -> None:
    """Take back the room's devices, or the one TRV ``entity_id`` names."""
    with (
        patch(f"{_CLIMATE}.check_critical_entities", AsyncMock()),
        patch(f"{_CLIMATE}.publish_kernel_verdict"),
    ):
        if entity_id is None:
            await BetterThermostat.async_set_devices_released(bt, False)
        else:
            await BetterThermostat.async_set_trv_released(bt, entity_id, False)


def _set_up(bt) -> list[list[str]]:
    return [call.args[0] for call in bt._initialize_trvs.await_args_list]


async def test_taking_the_devices_back_tries_every_held_trv():
    """The room's take-back tries each TRV although none has reported since."""
    bt, _states = _room_with_held_trvs()
    bt.devices_released = True

    await _take_back(bt, None)

    assert _set_up(bt) == [[FIRST_TRV], [SECOND_TRV]]
    assert not any(trv.awaiting_initialization for trv in bt.real_trvs.values())


async def test_taking_one_trv_back_tries_that_trv_only():
    """The other TRV was not asked for and keeps waiting for its report."""
    bt, _states = _room_with_held_trvs()
    bt.released_trvs = {FIRST_TRV}

    await _take_back(bt, FIRST_TRV)

    assert _set_up(bt) == [[FIRST_TRV]]
    assert bt.real_trvs[FIRST_TRV].awaiting_initialization is False
    assert bt.real_trvs[SECOND_TRV].awaiting_initialization is True
    assert bt.real_trvs[SECOND_TRV].initialization_held_back_on == (
        (SECOND_TRV, HELD_BACK_AT),
    )


@pytest.mark.parametrize("taken_back", [None, FIRST_TRV], ids=["room", "trv"])
async def test_a_trv_taken_back_while_unavailable_is_not_set_up(taken_back):
    """The take-back writes to no device that is gone."""
    bt, states = _room_with_held_trvs()
    bt.devices_released = taken_back is None
    bt.released_trvs = set() if taken_back is None else {FIRST_TRV}
    states[FIRST_TRV] = State(FIRST_TRV, STATE_UNAVAILABLE, last_updated=HELD_BACK_AT)

    await _take_back(bt, taken_back)

    assert [FIRST_TRV] not in _set_up(bt)
    assert bt.real_trvs[FIRST_TRV].awaiting_initialization is True


async def test_the_rooms_take_back_leaves_a_trv_released_on_its_own():
    """A TRV the user still holds on its own is not written to."""
    bt, _states = _room_with_held_trvs()
    bt.devices_released = True
    bt.released_trvs = {SECOND_TRV}

    await _take_back(bt, None)

    assert _set_up(bt) == [[FIRST_TRV]]
    assert bt.real_trvs[SECOND_TRV].awaiting_initialization is True


async def test_a_take_back_that_fails_again_waits_for_the_next_report():
    """The take-back is one try; the looks after it wait for a report again."""
    bt, _states = _room_with_held_trvs()
    del bt.real_trvs[SECOND_TRV]
    bt.released_trvs = {FIRST_TRV}
    bt._initialize_trvs = lambda entity_ids=None: BetterThermostat._initialize_trvs(
        bt, entity_ids
    )

    with (
        patch(f"{_CLIMATE}.init", autospec=True),
        patch(
            f"{_CLIMATE}.initial_tweak",
            autospec=True,
            side_effect=CommandCancelledError("dropped"),
        ) as tweak,
    ):
        await _take_back(bt, FIRST_TRV)
        await BetterThermostat._initialize_arrived_trvs(bt)

    trv = bt.real_trvs[FIRST_TRV]
    assert tweak.await_count == 1
    assert trv.awaiting_initialization is True
    assert trv.failed_initialization_attempts == 1
    assert trv.initialization_held_back_on == ((FIRST_TRV, HELD_BACK_AT),)
