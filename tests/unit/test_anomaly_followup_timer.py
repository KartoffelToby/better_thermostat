"""The anomaly follow-up waits on Home Assistant's timer.

A fault slot that is waiting out its dwell needs one more control cycle
when the dwell ends, long after the last sensor report. That wait runs on
Home Assistant's timer like every other deliberate wait of the control
loop, so Home Assistant's clock moves it and a test moves it with
``async_fire_time_changed``.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import patch

from homeassistant.util import dt as dt_util
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.core.fsm.anomaly import (
    AnomalyState,
    FaultPhase,
    FaultSlot,
)
from custom_components.better_thermostat.utils.controlling import (
    TaskManager,
    _schedule_anomaly_followup,
)
from tests.factories import ThermostatStandIn, make_state

_REQUEST = "custom_components.better_thermostat.utils.controlling.request_control_cycle"


def _suspecting_room(hass) -> ThermostatStandIn:
    """Return a room whose rapid loss slot ends its dwell at 1180 s."""
    bt = ThermostatStandIn()
    bt.device_name = "Test BT"
    bt.hass = hass
    bt.task_manager = TaskManager(hass)
    bt.kernel_state = make_state(
        anomaly_detection=True,
        anomaly=AnomalyState(
            rapid_loss=FaultSlot(phase=FaultPhase.SUSPECT, since=1000.0)
        ),
    )
    return bt


async def test_the_follow_up_fires_when_home_assistants_clock_reaches_it(hass):
    """Three minutes on Home Assistant's clock end the dwell of three minutes."""
    bt = _suspecting_room(hass)
    with patch(_REQUEST) as request:
        _schedule_anomaly_followup(bt, 1000.0)
        assert bt._anomaly_followup_due == 1180.0

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=181))
        await hass.async_block_till_done(wait_background_tasks=True)

    request.assert_called_once_with(bt)
    assert (bt._anomaly_followup_task, bt._anomaly_followup_due) == (None, None)


async def test_the_follow_up_waits_while_the_clock_has_not_reached_it(hass):
    """A minute into a dwell of three minutes nothing asks for a cycle."""
    bt = _suspecting_room(hass)
    with patch(_REQUEST) as request:
        _schedule_anomaly_followup(bt, 1000.0)

        async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=60))
        await hass.async_block_till_done()

        request.assert_not_called()
        assert bt._anomaly_followup_task is not None
        bt.task_manager.cancel_all()
        await hass.async_block_till_done(wait_background_tasks=True)
