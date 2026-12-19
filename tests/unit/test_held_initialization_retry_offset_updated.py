"""A held TRV is tried again when its offset reported during the failed attempt.

A late TRV whose offset reset could not be sent is held out of control until
its offset entity reports again. A look that starts while the attempt is still
under way skips the TRV, so a report that arrives before the attempt has ended
starts nothing. The attempt therefore looks again itself once it has ended,
and every such look counts toward the bound on failed attempts.
"""

import asyncio
from datetime import UTC, datetime, timedelta
from unittest.mock import MagicMock, patch

from homeassistant.const import UnitOfTemperature
from homeassistant.core import State

from custom_components.better_thermostat.climate import (
    LATE_TRV_INITIALIZATION_ATTEMPTS,
    BetterThermostat,
)
from custom_components.better_thermostat.model_fixes.types import (
    OffsetResetNotSentError,
)
from custom_components.better_thermostat.utils.const import CalibrationOutput
from tests.factories import ThermostatStandIn, trv_record

_CLIMATE = "custom_components.better_thermostat.climate"

LATE_TRV = "climate.late_trv"
OFFSET = "number.late_trv_temperature_offset"
READ_BEFORE_THE_WRITE = datetime(2026, 12, 12, 8, 0, tzinfo=UTC)


def _offset_state(value: str, *, seconds_later: int = 0) -> State:
    return State(
        OFFSET,
        value,
        last_updated=READ_BEFORE_THE_WRITE + timedelta(seconds=seconds_later),
    )


def _room_with_a_late_trv(
    states: dict[str, State],
) -> tuple[ThermostatStandIn, list[asyncio.Task[None]]]:
    """A running room whose one TRV awaits its initialisation, and its looks.

    The look and the setup run for real, and a look handed over as a
    background task starts at once, as Home Assistant starts it. The list
    holds every look started that way.
    """
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.is_removed = False
    bt.in_maintenance = False
    bt._trvs_initializing = set()
    bt.hass = MagicMock()
    bt.hass.config.units.temperature_unit = UnitOfTemperature.CELSIUS
    bt.hass.states.get.side_effect = states.get
    bt.real_trvs = {
        LATE_TRV: trv_record(
            entity_id=LATE_TRV,
            calibration=CalibrationOutput.LOCAL_BASED,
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


async def _no_offset(_bt, _entity_id) -> float:
    return 0.0


async def _look_for_the_late_trv(
    bt, looks_started, tweak, *, offset_read=_no_offset, track: MagicMock | None = None
) -> MagicMock:
    """Run one look and every look it starts; return the offset watch's tracker."""
    track = MagicMock() if track is None else track
    with (
        patch(f"{_CLIMATE}.init", autospec=True),
        patch(f"{_CLIMATE}.initial_tweak", autospec=True, side_effect=tweak),
        patch(
            f"{_CLIMATE}.get_calibration_offset", autospec=True, side_effect=offset_read
        ),
        patch(
            f"{_CLIMATE}.get_min_calibration_offset", autospec=True, return_value=-5.0
        ),
        patch(
            f"{_CLIMATE}.get_max_calibration_offset", autospec=True, return_value=5.0
        ),
        patch(
            f"{_CLIMATE}.get_calibration_offset_step", autospec=True, return_value=0.5
        ),
        patch(f"{_CLIMATE}.request_control_cycle"),
        patch(f"{_CLIMATE}.async_track_state_change_event", track),
    ):
        await BetterThermostat._initialize_arrived_trvs(bt)
        while pending := [look for look in looks_started if not look.done()]:
            await asyncio.gather(*pending)
    return track


def _live_states() -> dict[str, State]:
    return {
        LATE_TRV: State(
            LATE_TRV,
            "heat",
            {"min_temp": 5.0, "max_temp": 30.0, "temperature": 21.0},
            last_updated=READ_BEFORE_THE_WRITE,
        ),
        OFFSET: _offset_state("1.5"),
    }


async def test_an_offset_that_reported_during_the_refused_write_is_tried_again():
    """A report that came in before the watch on the offset existed is not lost.

    The reset reads the offset and starts a write the device refuses. The
    offset entity publishes a new value while that write is pending, so the
    failure names the state from before the write and no later report is
    promised. The TRV is tried again once the attempt has ended, and joins
    the room when that attempt goes through.
    """
    states = _live_states()
    bt, looks_started = _room_with_a_late_trv(states)
    attempts = 0

    async def refused_once(_bt, _entity_id):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            states[OFFSET] = _offset_state("2.0", seconds_later=5)
            raise OffsetResetNotSentError(OFFSET, READ_BEFORE_THE_WRITE)

    await _look_for_the_late_trv(bt, looks_started, refused_once)

    trv = bt.real_trvs[LATE_TRV]
    assert attempts == 2
    assert trv.awaiting_initialization is False
    assert trv.failed_initialization_attempts == 0
    assert bt._trvs_initializing == set()


async def test_an_offset_that_reports_while_the_attempt_winds_down_is_tried_again():
    """A report the watch took while the attempt was still running is not lost.

    The watch on the offset starts a look as soon as the offset reports. The
    attempt that set the watch up still reads the TRV's offsets then, and a
    look skips a TRV whose attempt is under way. The attempt looks again
    once it has ended.
    """
    states = _live_states()
    bt, looks_started = _room_with_a_late_trv(states)
    attempts = 0
    watch = MagicMock()

    async def refused_once(_bt, _entity_id):
        nonlocal attempts
        attempts += 1
        if attempts == 1:
            raise OffsetResetNotSentError(OFFSET, READ_BEFORE_THE_WRITE)

    async def offset_reports_during_the_read(_bt, _entity_id):
        if attempts == 1:
            states[OFFSET] = _offset_state("2.0", seconds_later=5)
            listener = watch.call_args.args[2]
            listener(MagicMock(data={"entity_id": OFFSET, "new_state": states[OFFSET]}))
        return 0.0

    await _look_for_the_late_trv(
        bt,
        looks_started,
        refused_once,
        offset_read=offset_reports_during_the_read,
        track=watch,
    )

    assert attempts == 2
    assert bt.real_trvs[LATE_TRV].awaiting_initialization is False


async def test_looks_the_attempt_starts_itself_count_toward_the_bound(caplog):
    """An offset that reports on every refused write cannot keep the TRV out.

    Each look the attempt starts is an attempt of its own. After the bound
    the TRV is driven on defaults, as after any other failing step.
    """
    states = _live_states()
    bt, looks_started = _room_with_a_late_trv(states)
    attempts = 0

    async def always_refused(_bt, _entity_id):
        nonlocal attempts
        attempts += 1
        read = states[OFFSET].last_updated
        states[OFFSET] = _offset_state("2.0", seconds_later=attempts)
        raise OffsetResetNotSentError(OFFSET, read)

    await _look_for_the_late_trv(bt, looks_started, always_refused)

    trv = bt.real_trvs[LATE_TRV]
    assert attempts == LATE_TRV_INITIALIZATION_ATTEMPTS
    assert len(looks_started) == LATE_TRV_INITIALIZATION_ATTEMPTS - 1
    assert trv.awaiting_initialization is False
    assert "it is driven on defaults" in caplog.text


async def test_an_offset_that_has_not_reported_is_left_to_its_watch():
    """Without a report during the attempt the TRV waits for the offset.

    The device refused the write and the offset still carries the state the
    reset read, so another attempt would meet the same cause. The watch on
    the offset stays in place for the report that has not come yet.
    """
    states = _live_states()
    bt, looks_started = _room_with_a_late_trv(states)
    attempts = 0

    async def refused(_bt, _entity_id):
        nonlocal attempts
        attempts += 1
        raise OffsetResetNotSentError(OFFSET, READ_BEFORE_THE_WRITE)

    track = await _look_for_the_late_trv(bt, looks_started, refused)

    trv = bt.real_trvs[LATE_TRV]
    assert attempts == 1
    assert looks_started == []
    assert trv.awaiting_initialization is True
    assert trv.failed_initialization_attempts == 1
    assert track.call_args.args[1] == [OFFSET]
    assert trv.stop_offset_return_watch is not None
