"""A remote-sensing change during the last reset still releases the held TRV.

A late TRV whose offset reset could not be sent is held back on what the
failed attempt saw. The tweak reads the remote-sensing sensor before it
sends the reset again. A change of that sensor while the reset is on its
way is one the attempt did not see, so it must count as an update since:
the TRV now regulates on a bound sensor and owes no reset any more. A
change the tweak did read is none since, and uses up no further attempt.
"""

import asyncio
from datetime import timedelta
from unittest.mock import patch

from homeassistant.const import STATE_OFF, STATE_ON
from homeassistant.core import State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from tests.unit.test_held_initialization_retry_remote_sensing import (
    _CLIMATE,
    HELD_BACK_AT,
    LATE_TRV,
    OFFSET,
    REMOTE_SENSING,
    _registry,
    _room_with_a_late_trv,
)

# The tweak sends the reset once on its way in and once more at its end.
FIRST_RESET = 1
LAST_RESET = RESETS_PER_TWEAK = 2
SENSOR_REPORTED_AT = HELD_BACK_AT + timedelta(seconds=5)


def _states_with_a_stale_offset() -> dict[str, State]:
    """The TRV is on its own sensor and carries an offset that must go."""
    return {
        LATE_TRV: State(
            LATE_TRV,
            "heat",
            {"min_temp": 5.0, "max_temp": 30.0, "temperature": 21.0},
            last_updated=HELD_BACK_AT,
        ),
        OFFSET: State(OFFSET, "-2.0", last_updated=HELD_BACK_AT),
        REMOTE_SENSING: State(REMOTE_SENSING, STATE_OFF, last_updated=HELD_BACK_AT),
    }


@pytest.fixture
def room_refusing_the_reset():
    """Yield a room whose late TRV refuses every reset of its offset.

    ``sensing_reports_during`` names the state the remote-sensing sensor
    reports while a reset is on its way, by the number of that reset.
    """
    states = _states_with_a_stale_offset()
    bt, looks_started = _room_with_a_late_trv(states)
    resets_sent = 0
    sensing_reports_during: dict[int, str] = {}

    async def refuse(*_args, **_kwargs) -> None:
        nonlocal resets_sent
        resets_sent += 1
        if resets_sent in sensing_reports_during:
            states[REMOTE_SENSING] = State(
                REMOTE_SENSING,
                sensing_reports_during[resets_sent],
                last_updated=SENSOR_REPORTED_AT,
            )
        raise HomeAssistantError("the device refused the write")

    bt.hass.services.async_call.side_effect = refuse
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
        patch(f"{_CLIMATE}.async_track_state_change_event"),
    ):
        yield bt, looks_started, sensing_reports_during


async def _look(bt, looks_started: list[asyncio.Task[None]]) -> None:
    """Run one look and every look it starts to its end."""
    await BetterThermostat._initialize_arrived_trvs(bt)
    while pending := [look for look in looks_started if not look.done()]:
        await asyncio.gather(*pending)


async def test_a_sensor_change_during_the_last_reset_sets_the_trv_up(
    room_refusing_the_reset,
):
    """The attempt that failed starts the next look, which owes no reset."""
    bt, looks_started, sensing_reports_during = room_refusing_the_reset
    sensing_reports_during[LAST_RESET] = STATE_ON

    await _look(bt, looks_started)

    trv = bt.real_trvs[LATE_TRV]
    assert len(looks_started) == 1
    assert trv.awaiting_initialization is False
    assert bt.hass.services.async_call.await_count == RESETS_PER_TWEAK


async def test_a_sensor_report_the_tweak_read_starts_no_further_look(
    room_refusing_the_reset,
):
    """A report before the tweak's last read of the sensor is none since.

    The sensor reports while the first reset is on its way and still rules
    a bound sensor out. The tweak reads that state before its last reset,
    so the failed attempt saw it and the TRV keeps its remaining attempts.
    """
    bt, looks_started, sensing_reports_during = room_refusing_the_reset
    sensing_reports_during[FIRST_RESET] = STATE_OFF

    await _look(bt, looks_started)

    trv = bt.real_trvs[LATE_TRV]
    assert looks_started == []
    assert trv.awaiting_initialization is True
    assert trv.failed_initialization_attempts == 1
    assert trv.initialization_held_back_on[-1] == (REMOTE_SENSING, SENSOR_REPORTED_AT)


async def test_a_sensor_that_did_not_change_starts_no_further_look(
    room_refusing_the_reset,
):
    """A refused reset alone leaves the TRV held back on what the attempt saw."""
    bt, looks_started, _ = room_refusing_the_reset

    await _look(bt, looks_started)

    trv = bt.real_trvs[LATE_TRV]
    assert looks_started == []
    assert trv.awaiting_initialization is True
    assert trv.failed_initialization_attempts == 1
    assert trv.initialization_held_back_on == (
        (LATE_TRV, HELD_BACK_AT),
        (OFFSET, HELD_BACK_AT),
        (REMOTE_SENSING, HELD_BACK_AT),
    )
