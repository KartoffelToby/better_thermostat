"""The IKEA LILJEBAGGE is driven with two setpoints only, whatever the calibration mode.

Firmware 1.1.6 of the LILJEBAGGE (Matter product id 20480) runs its own PID
controller on its own sensor. Every setpoint change throws away what that
controller has learned: it caps the valve at 40 % again and raises the cap
by 2 points a minute only while the temperature stalls. A setpoint that
follows the room every cycle so keeps the valve in that slow start for good,
and the radiator heats up slowly.

The quirk therefore writes the TRV's maximum while Better Thermostat asks
for heat, and its minimum while it asks for none. Whether it asks is read
from the setpoint the calibration computed, against the TRV's own reading,
so every calibration mode keeps deciding when to heat. A state is held for a
while before it switches back, so a demand that flickers does not move the
motor every cycle; a room that has reached its target closes the valve at
once.
"""

from __future__ import annotations

import importlib
from types import ModuleType
from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACAction, HVACMode
import pytest

from custom_components.better_thermostat.calibration import (
    calculate_calibration_setpoint,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.model_fixes.types import ModelQuirks
from custom_components.better_thermostat.utils.const import CalibrationMode
from tests.factories import ThermostatStandIn, make_state, trv_record

LILJEBAGGE_MODULE: ModuleType = importlib.import_module(
    "custom_components.better_thermostat.model_fixes.20480"
)
MIN_STATE_HOLD_SECONDS: float = LILJEBAGGE_MODULE.MIN_STATE_HOLD_SECONDS


def _as_model_quirks(module: object) -> ModelQuirks:
    """Narrow a quirk module to the surface the TRV record takes."""
    assert isinstance(module, ModelQuirks)
    return module


LILJEBAGGE = _as_model_quirks(LILJEBAGGE_MODULE)

ENTITY_ID = "climate.liljebagge_radiator_thermostat"
_CAL = "custom_components.better_thermostat.calibration"

LOWEST = 5.0
HIGHEST = 35.0
TARGET = 21.0
COLD_ROOM = 18.0
WARM_ROOM = 23.0
TRV_READING = 20.0

CONTROLLER_MODES = (
    CalibrationMode.MPC_CALIBRATION,
    CalibrationMode.MPC_V2_CALIBRATION,
    CalibrationMode.TPI_CALIBRATION,
    CalibrationMode.PID_CALIBRATION,
)
CASCADE_MODES = (
    CalibrationMode.DEFAULT,
    CalibrationMode.AGGRESSIVE_CALIBRATION,
    CalibrationMode.HEATING_POWER_CALIBRATION,
)


def _make_bt(
    mode: CalibrationMode = CalibrationMode.DEFAULT,
    *,
    room_temperature: float = COLD_ROOM,
    trv_temperature: float | None = TRV_READING,
    hvac_action: HVACAction = HVACAction.HEATING,
) -> ThermostatStandIn:
    """Return a thermostat with one LILJEBAGGE calibrated in ``mode``."""
    bt = ThermostatStandIn()
    bt.kernel_state = make_state()
    bt.clock = FakeClock()
    bt.name = "better_thermostat"
    bt.device_name = "Sixtens sovrum"
    bt.tolerance = 0.3
    bt.hvac_action = hvac_action
    bt.room_temperature = room_temperature
    bt.heat_target_temperature = TARGET
    bt.heating_power = 0.01
    bt.outdoor_sensor_entity_id = None
    bt.flow_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.bt_hvac_mode = HVACMode.HEAT
    bt.real_trvs = {
        ENTITY_ID: trv_record(
            entity_id=ENTITY_ID,
            model="20480",
            advanced={"calibration_mode": mode, "protect_overheating": False},
            current_temperature=trv_temperature,
            target_temp_step=0.5,
            min_temp=LOWEST,
            max_temp=HIGHEST,
            model_quirks=LILJEBAGGE,
        )
    }
    return bt


def _controller_reports(percent: float):
    """Patch the controller to ask for ``percent`` through the setpoint alone.

    The LILJEBAGGE has no valve entity, so a controller's valve command
    reaches it only as a setpoint.
    """
    calibrator = MagicMock()
    calibrator.cached.return_value = (percent, False)
    return patch(f"{_CAL}._balance_calibrator", return_value=calibrator)


def _at(seconds: float):
    """Patch the quirk's monotonic clock to read ``seconds``."""
    return patch.object(LILJEBAGGE_MODULE, "monotonic", return_value=seconds)


def _sent(bt: ThermostatStandIn, *, at: float, temperature: float) -> float:
    """Run the quirk at monotonic time ``at`` and send the setpoint it returns."""
    with _at(at):
        setpoint = LILJEBAGGE.fix_target_temperature_calibration(
            bt, ENTITY_ID, temperature
        )
    trv = bt.real_trvs[ENTITY_ID]
    trv.commanded_setpoint = setpoint
    trv.remember_setpoint_written(setpoint)
    return setpoint


def _cycle(bt: ThermostatStandIn, *, at: float, percent: float = 0.0) -> float | None:
    """Run one setpoint calibration at monotonic time ``at``."""
    with _at(at), _controller_reports(percent):
        return calculate_calibration_setpoint(bt, ENTITY_ID)


@pytest.mark.parametrize("mode", CONTROLLER_MODES)
def test_a_controller_asking_for_heat_writes_the_highest_setpoint(mode):
    """Any opening the controller asks for opens the valve as far as the head will."""
    bt = _make_bt(mode)

    assert _cycle(bt, at=1000.0, percent=15.0) == pytest.approx(HIGHEST)


@pytest.mark.parametrize("mode", CONTROLLER_MODES)
def test_a_controller_asking_for_no_heat_writes_the_lowest_setpoint(mode):
    """A closed valve command closes the head with the lowest setpoint it takes."""
    bt = _make_bt(mode, room_temperature=WARM_ROOM, hvac_action=HVACAction.IDLE)

    assert _cycle(bt, at=1000.0, percent=0.0) == pytest.approx(LOWEST)


@pytest.mark.parametrize("mode", CASCADE_MODES)
def test_a_cold_room_writes_the_highest_setpoint(mode):
    """The modes without a controller ask for heat while the room is cold."""
    bt = _make_bt(mode)

    assert _cycle(bt, at=1000.0) == pytest.approx(HIGHEST)


@pytest.mark.parametrize("mode", CASCADE_MODES)
def test_a_warm_room_writes_the_lowest_setpoint(mode):
    """The modes without a controller ask for no heat while the room is warm."""
    bt = _make_bt(mode, room_temperature=WARM_ROOM, hvac_action=HVACAction.IDLE)

    assert _cycle(bt, at=1000.0) == pytest.approx(LOWEST)


@pytest.mark.parametrize("mode", CONTROLLER_MODES + CASCADE_MODES)
def test_the_setpoint_stays_put_while_the_heat_demand_changes(mode):
    """A heat demand that grows or shrinks writes no new setpoint.

    Each new setpoint would cap the head's valve at 40 % again.
    """
    bt = _make_bt(mode)
    first = _cycle(bt, at=1000.0, percent=60.0)

    bt.room_temperature = 20.5
    bt.real_trvs[ENTITY_ID].current_temperature = 18.5
    second = _cycle(bt, at=1060.0, percent=10.0)

    assert first == second == pytest.approx(HIGHEST)


def test_a_close_shortly_after_heat_started_waits_while_the_room_is_below_target():
    """A demand that drops out for a moment does not move the motor twice."""
    bt = _make_bt()
    assert _sent(bt, at=1000.0, temperature=22.0) == pytest.approx(HIGHEST)

    bt.room_temperature = 20.8
    held = _sent(bt, at=1100.0, temperature=19.0)
    released = _sent(bt, at=1000.0 + MIN_STATE_HOLD_SECONDS, temperature=19.0)

    assert held == pytest.approx(HIGHEST)
    assert released == pytest.approx(LOWEST)


def test_a_room_at_its_target_closes_the_valve_at_once():
    """Reaching the target ends the heating hold so the room does not overheat."""
    bt = _make_bt()
    _sent(bt, at=1000.0, temperature=22.0)

    bt.room_temperature = TARGET
    setpoint = _sent(bt, at=1060.0, temperature=19.0)

    assert setpoint == pytest.approx(LOWEST)


@pytest.mark.parametrize(
    ("target_offset", "room_offset", "closes_at_once"),
    [
        # +2: the room at the unshifted target is still 2 K below the one
        # Better Thermostat heats to.
        (2.0, 0.0, False),
        (2.0, 2.0, True),
        # -2: the room 2 K below the unshifted target has reached it.
        (-2.0, -2.0, True),
    ],
)
def test_the_hold_ends_at_the_target_shifted_by_the_offset(
    target_offset, room_offset, closes_at_once
):
    """The target the room has to reach is the one the offset regulates to."""
    bt = _make_bt()
    bt.target_offset = target_offset
    _sent(bt, at=1000.0, temperature=22.0)

    bt.room_temperature = TARGET + room_offset
    setpoint = _sent(bt, at=1060.0, temperature=19.0)

    assert setpoint == pytest.approx(LOWEST if closes_at_once else HIGHEST)


def test_heat_shortly_after_a_close_waits_for_the_hold():
    """A demand that comes back at once does not reopen the valve straight away."""
    bt = _make_bt(room_temperature=WARM_ROOM)
    assert _sent(bt, at=1000.0, temperature=19.0) == pytest.approx(LOWEST)

    bt.room_temperature = 20.5
    held = _sent(bt, at=1100.0, temperature=22.0)
    released = _sent(bt, at=1000.0 + MIN_STATE_HOLD_SECONDS, temperature=22.0)

    assert held == pytest.approx(LOWEST)
    assert released == pytest.approx(HIGHEST)


def test_without_a_trv_reading_the_setpoint_passes_through():
    """Without the head's reading there is no demand to read; nothing is changed."""
    bt = _make_bt(trv_temperature=None)

    setpoint = _sent(bt, at=1000.0, temperature=22.5)

    assert setpoint == pytest.approx(22.5)


def test_a_close_computed_but_not_sent_holds_nothing():
    """A cycle that sends no setpoint, as one in OFF, starts no hold.

    The head still holds the heating setpoint, so heat asked for right after
    is that setpoint and no motor move.
    """
    bt = _make_bt(room_temperature=WARM_ROOM)
    _sent(bt, at=0.0, temperature=22.0)
    with _at(1000.0):
        LILJEBAGGE.fix_target_temperature_calibration(bt, ENTITY_ID, 19.0)

    bt.room_temperature = 20.5
    setpoint = _sent(bt, at=1100.0, temperature=24.0)

    assert setpoint == pytest.approx(HIGHEST)


def test_heat_computed_but_not_sent_holds_nothing():
    """A heating setpoint the cycle did not send does not keep the head open later."""
    bt = _make_bt()
    _sent(bt, at=0.0, temperature=19.0)
    with _at(1000.0):
        LILJEBAGGE.fix_target_temperature_calibration(bt, ENTITY_ID, 22.0)

    setpoint = _sent(bt, at=1100.0, temperature=19.0)

    assert setpoint == pytest.approx(LOWEST)


def test_a_take_back_ends_the_hold_of_the_ownership_before():
    """A TRV taken back is driven by the demand of now, not by an earlier close."""
    bt = _make_bt(room_temperature=WARM_ROOM)
    _sent(bt, at=1000.0, temperature=19.0)
    trv = bt.real_trvs[ENTITY_ID]
    trv.handovers += 2

    bt.room_temperature = COLD_ROOM
    setpoint = _sent(bt, at=1100.0, temperature=24.0)

    assert setpoint == pytest.approx(HIGHEST)


def test_heat_wanted_again_keeps_the_hold_running_from_its_switch():
    """A cycle that asks for the state the head already holds does not restart the hold.

    The heating setpoint went out at 1000 s and was asked for again at
    1500 s, so a close at 1650 s comes after a full hold and goes out.
    """
    bt = _make_bt()
    _sent(bt, at=1000.0, temperature=22.0)
    _sent(bt, at=1500.0, temperature=22.0)

    bt.room_temperature = 20.8
    setpoint = _sent(bt, at=1000.0 + MIN_STATE_HOLD_SECONDS + 50.0, temperature=19.0)

    assert setpoint == pytest.approx(LOWEST)


def test_a_cycle_after_a_take_back_that_sends_nothing_starts_no_hold():
    """The setpoint sent before a take back does not hold a state chosen after it.

    The closing setpoint went out before the TRV was released and taken
    back. A cycle in the new ownership computes a close and sends nothing,
    so heat asked for right after goes out at once.
    """
    bt = _make_bt(room_temperature=WARM_ROOM)
    _sent(bt, at=0.0, temperature=19.0)
    bt.real_trvs[ENTITY_ID].handovers += 2
    with _at(1000.0):
        LILJEBAGGE.fix_target_temperature_calibration(bt, ENTITY_ID, 19.0)

    bt.room_temperature = COLD_ROOM
    setpoint = _sent(bt, at=1100.0, temperature=24.0)

    assert setpoint == pytest.approx(HIGHEST)


def test_a_setpoint_passed_through_without_a_reading_ends_the_hold():
    """A setpoint the quirk let through unchanged is what the head holds.

    The closing setpoint went out, then a cycle without a TRV reading sent
    the calibrated setpoint above the middle of the range. The head is no
    longer closed, so heat asked for right after goes out at once.
    """
    bt = _make_bt(room_temperature=WARM_ROOM)
    _sent(bt, at=1000.0, temperature=19.0)
    trv = bt.real_trvs[ENTITY_ID]
    reading = trv.current_temperature
    trv.current_temperature = None
    _sent(bt, at=1050.0, temperature=25.0)
    trv.current_temperature = reading

    bt.room_temperature = COLD_ROOM
    setpoint = _sent(bt, at=1100.0, temperature=24.0)

    assert setpoint == pytest.approx(HIGHEST)
