"""Which answer of the calibration a TRV takes over while its valve rests."""

from dataclasses import replace
from datetime import UTC, datetime
from unittest.mock import patch

from homeassistant.components.climate.const import HVACAction
import pytest

from custom_components.better_thermostat.core.fsm.quiet_valve import (
    QuietValve,
    ValveCorrection,
)
from custom_components.better_thermostat.trv import Trv, TrvCapabilities
from custom_components.better_thermostat.utils import quiet_valve as module
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.quiet_valve import (
    mean_resting_percent,
    rest_on_setting,
    resting_command,
    resting_commands,
    resting_valve_heats,
)
from tests.factories import make_bt, make_state, trv_record

TRV = "climate.trv"
START = QuietValve(18.0, datetime(2026, 1, 2, 23, 0, tzinfo=UTC), 0.0)
SHUT = replace(START, correction=ValveCorrection.SHUT)
OPEN = replace(START, set_at_monotonic=3600.0, correction=ValveCorrection.OPEN)
CLOSE = replace(START, set_at_monotonic=3600.0, correction=ValveCorrection.CLOSE)


def _bt(output, setting=START, *, mode=CalibrationMode.MPC_V2_CALIBRATION):
    bt = make_bt(trv_ids=(TRV,))
    bt.heat_target_temperature = 18.0
    bt.target_offset = 0.0
    bt.cooler_entity_id = None
    bt.sleep_valve_tolerance_kelvin = 1.0
    bt.hvac_action = HVACAction.HEATING
    trv = bt.real_trvs[TRV]
    trv.advanced = {"calibration": output, "calibration_mode": mode}
    trv.current_temperature = 19.0
    _on(bt, setting)
    return bt


def _on(bt, setting):
    bt.kernel_state = make_state(quiet_valve=setting)


def _rest(bt, *, percent=None, setpoint=None, calibration_offset=None):
    trv = bt.real_trvs[TRV]
    trv.calibration_balance = (
        None if percent is None else {"valve_percent": percent, "apply_valve": True}
    )
    with (
        patch.object(module, "defers_to_bound_sensor", return_value=False),
        patch.object(
            Trv, "capabilities", return_value=TrvCapabilities(supports_valve_write=True)
        ),
    ):
        written = rest_on_setting(bt, TRV, setpoint, calibration_offset)
        assert (trv.resting_command is not None) == (
            resting_command(bt, TRV) is not None
        )
    balance = trv.calibration_balance
    return written, None if balance is None else balance["valve_percent"]


@pytest.mark.parametrize(
    ("setting", "answer", "taken"),
    [
        (OPEN, 60, 60),
        (OPEN, 40, 40),
        (OPEN, 20, 40),
        (CLOSE, 20, 20),
        (CLOSE, 60, 40),
        (replace(START, target_temperature=19.0), 20, 20),
        (replace(START, target_temperature=19.0), 60, 60),
    ],
    ids=[
        "open_wider",
        "open_same",
        "open_but_answer_closes",
        "close_further",
        "close_but_answer_opens",
        "new_target_down",
        "new_target_up",
    ],
)
def test_a_correction_only_takes_an_answer_that_leads_back(setting, answer, taken):
    """An answer the other way would drive the room further off."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    assert _rest(bt, percent=40, setpoint=20.0)[1] == 40

    _on(bt, setting)

    assert _rest(bt, percent=answer, setpoint=20.0)[1] == taken
    assert _rest(bt, percent=99, setpoint=20.0)[1] == taken


def test_an_answer_that_is_turned_down_writes_no_setpoint_of_its_own():
    """A closed valve's setpoint would close the one that stays open."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    _rest(bt, percent=40, setpoint=20.0)
    _on(bt, OPEN)

    (setpoint, _), _ = _rest(bt, percent=0, setpoint=12.0)
    assert setpoint is None
    (setpoint, _), _ = _rest(bt, percent=40, setpoint=20.5)
    assert setpoint == 20.5


def test_the_calibration_is_asked_again_until_it_has_an_answer():
    """A TRV that has not reported yet rests from its first answer on."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)

    _rest(bt, percent=None, setpoint=20.0)
    assert bt.real_trvs[TRV].resting_command is None

    assert _rest(bt, percent=35, setpoint=20.0)[1] == 35
    assert _rest(bt, percent=70, setpoint=20.0)[1] == 35


@pytest.mark.parametrize(
    ("output", "missing"),
    [
        (CalibrationOutput.TARGET_TEMP_BASED, {"setpoint": None}),
        (CalibrationOutput.LOCAL_BASED, {"setpoint": 18.0, "calibration_offset": None}),
    ],
)
def test_an_incomplete_answer_is_not_held(output, missing):
    """Holding it would leave the TRV on its old command until the next setting."""
    bt = _bt(output)

    _rest(bt, percent=30, **missing)

    assert bt.real_trvs[TRV].resting_command is None


@pytest.mark.parametrize(
    ("shifts_setpoint", "calibration_offset", "taken"),
    [(False, -3.0, -3.0), (False, 3.0, 1.0), (True, 3.0, 3.0), (True, -3.0, 1.0)],
)
def test_an_offset_opens_by_its_direction_on_the_device(
    shifts_setpoint, calibration_offset, taken
):
    """Most TRVs add the offset to their reading, some to their setpoint."""
    bt = _bt(CalibrationOutput.LOCAL_BASED)
    with patch.object(
        module, "local_calibration_shifts_setpoint", return_value=shifts_setpoint
    ):
        _rest(bt, percent=30, setpoint=18.0, calibration_offset=1.0)
        _on(bt, OPEN)
        (_, held), _ = _rest(
            bt, percent=50, setpoint=18.0, calibration_offset=calibration_offset
        )

    assert held == taken


def test_a_closed_trv_that_opened_by_itself_gets_a_lower_setpoint():
    """It reads less than the setpoint that was to keep it closed."""
    bt = _bt(CalibrationOutput.TARGET_TEMP_BASED)
    (setpoint, _), _ = _rest(bt, percent=0, setpoint=17.5)
    assert setpoint == 17.0
    _on(bt, CLOSE)

    bt.real_trvs[TRV].current_temperature = 17.2
    (setpoint, _), _ = _rest(bt, percent=0, setpoint=15.0)
    assert setpoint == 17.0

    _on(bt, replace(CLOSE, set_at_monotonic=7200.0))
    bt.real_trvs[TRV].current_temperature = 16.8
    (setpoint, _), _ = _rest(bt, percent=0, setpoint=15.0)
    assert setpoint == 15.0


@pytest.mark.parametrize("ends", ["sleep", "cooling"])
def test_the_calibration_is_followed_again_afterwards(ends):
    """Nothing of the resting command is left for the next night."""
    bt = _bt(CalibrationOutput.TARGET_TEMP_BASED)
    _rest(bt, percent=30, setpoint=21.0)

    if ends == "sleep":
        _on(bt, None)
    else:
        bt.hvac_action = HVACAction.COOLING

    assert _rest(bt, percent=30, setpoint=22.5) == ((22.5, None), 30)
    assert bt.real_trvs[TRV].resting_command is None


def test_a_trv_on_the_room_sensor_is_left_alone():
    """It regulates on the room itself and is sent the target."""
    bt = _bt(CalibrationOutput.TARGET_TEMP_BASED)
    with patch.object(module, "defers_to_bound_sensor", return_value=True):
        assert rest_on_setting(bt, TRV, 18.0, None) == (18.0, None)

    assert bt.real_trvs[TRV].resting_command is None


def test_a_command_keeps_the_time_it_was_given():
    """A setting that moves nothing is no correction to show."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    _rest(bt, percent=40, setpoint=20.0)
    given_at = bt.clock.now()
    later = replace(OPEN, set_at=datetime(2026, 1, 3, 0, 0, tzinfo=UTC))
    _on(bt, later)
    bt.clock.advance(3600.0)

    _rest(bt, percent=20, setpoint=20.0)
    (command,) = resting_commands(bt)
    assert command.setting == later
    assert command.given_at == given_at

    _on(bt, replace(later, set_at_monotonic=7200.0))
    _rest(bt, percent=60, setpoint=20.0)
    (command,) = resting_commands(bt)
    assert command.given_at == bt.clock.now()


@pytest.mark.parametrize(("percent", "heats"), [(20, True), (0, False), (None, None)])
def test_a_resting_valve_heats_while_it_is_open(percent, heats):
    """The room's temperature says nothing about a valve that does not follow it."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    if percent is not None:
        _rest(bt, percent=percent, setpoint=20.0)

    assert resting_valve_heats(bt) is heats


def test_a_shut_setting_overrules_the_opening_planned_for_later():
    """Neither the opening nor the setpoint that belongs to it goes out."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED, SHUT)

    (setpoint, _), opening = _rest(bt, percent=7, setpoint=22.0)

    assert opening == 0
    assert setpoint is None
    assert resting_valve_heats(bt) is False


def test_a_shut_setting_keeps_a_trv_with_its_own_regulator_closed():
    """A setpoint for a narrow opening would let it heat the warm room."""
    bt = _bt(CalibrationOutput.TARGET_TEMP_BASED, SHUT)

    (setpoint, _), _ = _rest(bt, percent=7, setpoint=22.0)

    assert setpoint == 17.0
    assert resting_valve_heats(bt) is False


def test_a_group_reports_the_mean_of_its_openings():
    """Its one controller knows a single opening for the room."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    assert mean_resting_percent(bt) is None
    _rest(bt, percent=40, setpoint=20.0)
    other = trv_record(entity_id="climate.other")
    other.resting_command = replace(resting_commands(bt)[0], valve_percent=20)
    bt.real_trvs["climate.other"] = other

    assert mean_resting_percent(bt) == 30


@pytest.fixture
def valve_driven():
    """Let every TRV take an opening written to its valve."""
    with patch.object(
        Trv, "capabilities", return_value=TrvCapabilities(supports_valve_write=True)
    ):
        yield


@pytest.mark.parametrize(
    ("cap", "mean", "heats"), [(100, 60, True), (20, 20, True), (0, 0, False)]
)
@pytest.mark.usefixtures("valve_driven")
def test_a_cap_lowered_in_the_night_is_what_the_valve_rests_on(cap, mean, heats):
    """The controller and the shown action read the opening that goes out."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    assert _rest(bt, percent=60, setpoint=20.0)[1] == 60

    bt.real_trvs[TRV].valve_max_opening = cap

    assert _rest(bt, percent=99, setpoint=20.0)[1] == mean
    assert mean_resting_percent(bt) == mean
    assert resting_valve_heats(bt) is heats


@pytest.mark.usefixtures("valve_driven")
def test_a_setpoint_that_stays_is_not_reported_as_capped():
    """The cap goes into the next setpoint; this one still opens the valve."""
    bt = _bt(CalibrationOutput.TARGET_TEMP_BASED)
    (before, _), _ = _rest(bt, percent=60, setpoint=20.0)

    bt.real_trvs[TRV].valve_max_opening = 0

    (after, _), _ = _rest(bt, percent=0, setpoint=12.0)
    assert after == before == 20.0
    assert mean_resting_percent(bt) == 60
    assert resting_valve_heats(bt) is True


@pytest.mark.usefixtures("valve_driven")
def test_a_cap_raised_again_gives_the_opening_back():
    """The setting still stands, and the cap is all that held it down."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    _rest(bt, percent=60, setpoint=20.0)
    bt.real_trvs[TRV].valve_max_opening = 20
    _rest(bt, percent=60, setpoint=20.0)

    bt.real_trvs[TRV].valve_max_opening = 80

    assert _rest(bt, percent=60, setpoint=20.0)[1] == 60


@pytest.mark.usefixtures("valve_driven")
def test_a_correction_that_changes_nothing_under_the_cap_is_none():
    """The valve stands at the cap already, so no new time is shown."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    _rest(bt, percent=60, setpoint=20.0)
    given_at = resting_commands(bt)[0].given_at
    bt.real_trvs[TRV].valve_max_opening = 20
    bt.clock.advance(3600.0)
    _on(bt, CLOSE)

    assert _rest(bt, percent=40, setpoint=20.0)[1] == 20
    assert resting_commands(bt)[0].given_at == given_at


def _with_a_trv_left_to_itself(bt):
    other = trv_record(entity_id="climate.other")
    other.advanced = {
        "calibration": CalibrationOutput.TARGET_TEMP_BASED,
        "calibration_mode": CalibrationMode.NO_CALIBRATION,
    }
    bt.real_trvs["climate.other"] = other


@pytest.mark.parametrize(("percent", "heats"), [(20, True), (0, None)])
def test_a_closed_valve_does_not_speak_for_a_trv_that_does_not_rest(percent, heats):
    """That TRV follows the room, and the room says whether it needs heat."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    _with_a_trv_left_to_itself(bt)
    _rest(bt, percent=percent, setpoint=20.0)

    assert resting_valve_heats(bt) is heats


@pytest.mark.parametrize("gone", ["released", "unavailable"])
def test_a_trv_out_of_reach_asks_for_no_heat(gone):
    """What Better Thermostat does not drive leaves the closed valves the word."""
    bt = _bt(CalibrationOutput.DIRECT_VALVE_BASED)
    _with_a_trv_left_to_itself(bt)
    _rest(bt, percent=0, setpoint=20.0)

    if gone == "released":
        bt.released_trvs = {"climate.other"}
    with patch.object(
        module,
        "is_trv_available",
        side_effect=lambda _, entity_id: gone == "released" or entity_id == TRV,
    ):
        assert resting_valve_heats(bt) is False
