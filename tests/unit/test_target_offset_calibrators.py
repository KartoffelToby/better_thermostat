"""Every balance calibrator regulates toward the offset heating target."""

from unittest.mock import MagicMock, patch

import pytest

from custom_components.better_thermostat import calibration
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.utils.calibration.mpc import MpcState
from custom_components.better_thermostat.utils.calibration.mpc_v2 import MpcV2State
from custom_components.better_thermostat.utils.calibration.pid import PIDState
from custom_components.better_thermostat.utils.calibration.tpi import TpiState
from custom_components.better_thermostat.utils.state_manager import (
    MpcV2ReidData,
    MpcV2ReidRuntime,
)
from tests.factories import ThermostatStandIn, make_state, trv_record

_TRV = "climate.trv"
_BASE_TARGET = 22.0
_OFFSET = 1.5


class _Store:
    """In-memory state manager answering every calibrator's accessors."""

    def __init__(self) -> None:
        self.pid: dict[str, PIDState] = {}
        self.mpc_v2_reid: dict[str, MpcV2ReidData] = {}
        self._tpi: dict[str, TpiState] = {}
        self.mpc: dict[str, MpcState] = {}
        self._mpc_v2: dict[str, MpcV2State] = {}
        self._reid_runtime: dict[str, MpcV2ReidRuntime] = {}

    @property
    def state(self) -> _Store:
        return self

    def get_tpi(self, key):
        return self._tpi.setdefault(key, TpiState())

    def set_tpi(self, key, value):
        self._tpi[key] = value

    def get_mpc(self, key):
        return self.mpc.setdefault(key, MpcState())

    def set_mpc(self, key, value):
        self.mpc[key] = value

    def set_pid(self, key, value):
        self.pid[key] = value

    def reset_pid_states(self, prefix):
        keys = [key for key in self.pid if key.startswith(prefix)]
        for key in keys:
            del self.pid[key]
        return len(keys)

    def get_mpc_v2_live(self, key, params):
        return self._mpc_v2.setdefault(key, MpcV2State())

    def set_mpc_v2_live(self, key, value):
        self._mpc_v2[key] = value

    def get_mpc_v2_reid(self, key):
        return None

    def get_mpc_v2_reid_runtime(self, key):
        return self._reid_runtime.setdefault(key, MpcV2ReidRuntime())


def _room() -> ThermostatStandIn:
    bt = ThermostatStandIn()
    bt.kernel_state = make_state()
    bt.device_name = "Test BT"
    bt.unique_id = "uid"
    bt.device_id = "device"
    bt.entry_id = "entry"
    bt.heat_target_temperature = _BASE_TARGET
    bt.target_offset = _OFFSET
    bt.cooler_entity_id = None
    bt.room_temperature = 20.0
    bt.room_temperature_filtered = None
    bt.temperature_slope = 0.0
    bt.tolerance = 0.0
    bt.distribute_valve_by_trv_temperature = False
    bt.learning_held = False
    bt.devices_released = False
    bt.released_trvs = set()
    bt.heating_power = 0.04
    bt.heat_loss_rate = 0.02
    bt.window_open = False
    bt.door_open = False
    bt.contact_open = False
    bt.contact_sensed_open = False
    bt.call_for_heat = True
    bt.bt_hvac_mode = "heat"
    bt.outdoor_sensor_entity_id = None
    bt.weather_entity_id = None
    bt.hass.states.get.return_value = None
    bt.clock = FakeClock(monotonic_value=1_000.0)
    bt.dispatched_control_cycle = None
    bt.schedule_save_state = MagicMock()
    bt.real_trvs = {
        _TRV: trv_record(
            entity_id=_TRV,
            advanced={},
            current_temperature=21.0,
            min_temp=5.0,
            max_temp=30.0,
        )
    }
    bt.state_mgr = _Store()
    return bt


def _target_of_input(call) -> float:
    return call.args[0].target_temperature


def _target_of_pid(call) -> float:
    return call.args[1]


@pytest.mark.parametrize(
    ("compute", "seam", "target_of"),
    [
        pytest.param("_compute_tpi_balance", "compute_tpi", _target_of_input, id="tpi"),
        pytest.param("_compute_mpc_balance", "compute_mpc", _target_of_input, id="mpc"),
        pytest.param(
            "_compute_mpc_v2_balance", "compute_mpc_v2", _target_of_input, id="mpc_v2"
        ),
        pytest.param("_compute_pid_balance", "compute_pid", _target_of_pid, id="pid"),
    ],
)
def test_calibrator_is_given_the_offset_target(compute, seam, target_of):
    """The controller runs on the heating target plus the offset."""
    bt = _room()
    real = getattr(calibration, seam)

    with patch.object(calibration, seam, wraps=real) as controller:
        getattr(calibration, compute)(bt, _TRV)

    assert controller.call_count == 1
    assert target_of(controller.call_args) == pytest.approx(_BASE_TARGET + _OFFSET)
