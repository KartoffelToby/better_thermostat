"""The learned cooling time constant survives a restart and feeds the grade.

The heat loss tracker learns it from cycles that take hours, so a restart
must not throw it away. The store keeps it next to the two learned rates,
the thermostat hands it to the tracker and back, and the insulation sensor
grades a room without an accepted fit by it.
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
from unittest.mock import MagicMock, patch

from homeassistant.components.climate.const import HVACAction
import pytest

from custom_components.better_thermostat.climate import BetterThermostat
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.sensor import BetterThermostatInsulationSensor
from custom_components.better_thermostat.utils.const import CalibrationMode
from custom_components.better_thermostat.utils.state_manager import (
    FilterState,
    RuntimeState,
    StateManager,
    ThermalStats,
    _deserialize,
    _serialize,
    write_thermal,
)
from custom_components.better_thermostat.utils.thermal_learning import (
    HeatLossTracker,
    HeatLossUpdate,
)
from tests.factories import ThermostatStandIn, make_calibration_balance, trv_record
from tests.unit.test_sensor import _make_bt_climate

_NOW = datetime(2026, 1, 1, 12, 0, tzinfo=UTC)


def _manager() -> StateManager:
    """Return a state manager whose store writes nowhere."""
    with patch("custom_components.better_thermostat.utils.state_manager.Store"):
        return StateManager(MagicMock(), "entry_1")


class TestTheStoreKeepsTheTimeConstant:
    """The time constant is stored with the learned rates."""

    def test_it_is_written_with_the_rates(self):
        """The stored thermal section names it."""
        assert write_thermal(ThermalStats(cooling_time_constant_minutes=900.0)) == {
            "heating_power": None,
            "heat_loss_rate": None,
            "cooling_time_constant_minutes": 900.0,
        }

    def test_it_survives_a_roundtrip(self):
        """What is written is what is read."""
        original = RuntimeState(
            thermal=ThermalStats(cooling_time_constant_minutes=900.0)
        )

        restored = _deserialize(_serialize(original))

        assert restored.thermal.cooling_time_constant_minutes == 900.0

    def test_a_store_written_before_it_existed_reads_as_not_learned(self):
        """An older store carries the two rates only."""
        raw = json.loads(
            json.dumps(
                _serialize(RuntimeState(thermal=ThermalStats(heat_loss_rate=0.03)))
            )
        )
        del raw["thermal"]["cooling_time_constant_minutes"]

        restored = _deserialize(raw)

        assert restored.thermal.heat_loss_rate == 0.03
        assert restored.thermal.cooling_time_constant_minutes is None

    @pytest.mark.parametrize("unusable", [float("nan"), float("inf"), 0.0, -30.0])
    def test_a_value_no_room_has_is_not_handed_out(self, unusable):
        """A time constant is a positive, finite number of minutes."""
        mgr = _manager()
        mgr.thermal = ThermalStats(cooling_time_constant_minutes=unusable)

        assert mgr.clamped_thermal().cooling_time_constant_minutes is None

    def test_a_learned_value_is_handed_out_as_stored(self):
        """A plausible value passes unchanged."""
        mgr = _manager()
        mgr.thermal = ThermalStats(cooling_time_constant_minutes=900.0)

        assert mgr.clamped_thermal().cooling_time_constant_minutes == 900.0

    def test_a_non_finite_value_is_not_recorded(self):
        """A bad sample cannot be persisted and reloaded."""
        mgr = _manager()

        mgr.record_thermal(ThermalStats(cooling_time_constant_minutes=float("nan")))

        assert mgr.thermal.cooling_time_constant_minutes is None


class TestTheThermostatCarriesTheTimeConstant:
    """The thermostat hands the time constant to the store and back."""

    def test_a_save_records_it(self):
        """The value the tracker learned goes into the store."""
        bt = ThermostatStandIn()
        bt.state_mgr = MagicMock()
        bt.heating_power = 0.02
        bt.heat_loss_rate = 0.01
        bt.cooling_time_constant_minutes = 900.0
        bt.room_temperature_ema = None
        bt.temperature_slope = None
        bt.clock = FakeClock(now_value=_NOW, monotonic_value=1000.0)
        bt._room_temperature_ema_monotonic = None

        BetterThermostat._record_runtime_to_state(bt)

        bt.state_mgr.record_thermal.assert_called_once_with(
            ThermalStats(
                heating_power=0.02,
                heat_loss_rate=0.01,
                cooling_time_constant_minutes=900.0,
            )
        )

    def test_a_restart_restores_it(self):
        """The stored value is the tracker's again after the load."""
        bt = ThermostatStandIn()
        bt.state_loaded = True
        bt.state_mgr = MagicMock()
        bt.state_mgr.clamped_thermal.return_value = ThermalStats(
            cooling_time_constant_minutes=900.0
        )
        bt.state_mgr.filters = FilterState()
        bt.cooling_time_constant_minutes = None

        BetterThermostat._hydrate_thermal_from_state(bt)

        assert bt.cooling_time_constant_minutes == 900.0

    def test_the_property_is_the_trackers_value(self):
        """The thermostat holds no copy of its own."""
        bt = ThermostatStandIn()
        bt._loss_tracker = HeatLossTracker(cooling_time_constant_minutes=900.0)

        assert BetterThermostat.cooling_time_constant_minutes.__get__(bt) == 900.0

        BetterThermostat.cooling_time_constant_minutes.__set__(bt, 700.0)
        assert bt._loss_tracker.cooling_time_constant_minutes == 700.0

    @pytest.mark.asyncio
    async def test_the_tracker_gets_the_outdoor_temperature(self):
        """Without it no cycle could teach the time constant."""
        bt = ThermostatStandIn()
        bt._loss_tracker = MagicMock()
        bt._loss_tracker.update.return_value = HeatLossUpdate()
        bt._compute_hvac_action = MagicMock(return_value=HVACAction.IDLE)
        bt._get_outdoor_temperature = MagicMock(return_value=4.5)
        bt.room_temperature = 20.5
        bt.clock = FakeClock(now_value=_NOW, monotonic_value=1000.0)
        bt.contact_sensed_open = False
        bt.learning_held = False

        await BetterThermostat.calculate_heat_loss(bt)

        assert bt._loss_tracker.update.call_args.kwargs["outdoor_temperature"] == 4.5


def _room(*, fitted: float | None, learned: float | None):
    """Return an observed MPC v2 room with the two time constants, in minutes."""
    debug = {
        "T_room_hat": 21.0,
        "T_rad_hat": 30.0,
        "D_hat_K_per_min": 0.0,
        "tau_room_min": 480.0,
        "coupling_rad_room": 0.5,
        "group_valve_pct": 40.0,
        "distributed_valve_pct": 40.0,
        "controller_version": "v2",
        "reid_tau_room": fitted,
        "reid_gain": None,
    }
    bt = _make_bt_climate(
        real_trvs={
            "trv_1": trv_record(
                entity_id="trv_1",
                calibration_balance=make_calibration_balance(
                    CalibrationMode.MPC_V2_CALIBRATION, debug
                ),
            )
        },
        cooling_time_constant_minutes=learned,
    )
    bt.clock = MagicMock(monotonic=lambda: 1000.0)
    bt.anomaly_evidence.record_mpc_v2_diagnostics(
        now_monotonic=1000.0,
        room_temperature_hat=20.0,
        radiator_temperature_hat=25.0,
        disturbance_kelvin_per_min=0.0,
        disturbance_at_bound=False,
        normalised_innovation=0.0,
        room_time_constant_minutes=80.0,
        k_rad_room_per_min=0.005,
        k_loss_per_min=0.001,
        learning_held=True,
        room_temperature=20.0,
        contact_open=False,
        commanded_valve_percent=None,
    )
    return bt


class TestTheGradeFallsBackToTheCoolingTimeConstant:
    """A room without an accepted fit is graded by what its cooling taught."""

    @pytest.mark.parametrize(
        ("learned", "state"), [(300.0, "poor"), (700.0, "average"), (1200.0, "good")]
    )
    def test_a_room_without_a_fit_is_graded_by_its_cooling(self, learned, state):
        """A room with several TRVs gets no fit, and still gets a grade."""
        sensor = BetterThermostatInsulationSensor(_room(fitted=None, learned=learned))

        assert sensor.native_value == state

    def test_an_accepted_fit_wins(self):
        """The fit reads heating and cooling, so it is the better source."""
        sensor = BetterThermostatInsulationSensor(_room(fitted=1200.0, learned=300.0))

        assert sensor.native_value == "good"

    def test_a_room_that_learned_neither_is_not_graded(self):
        """Without an outdoor temperature no cooling cycle teaches the room."""
        sensor = BetterThermostatInsulationSensor(_room(fitted=None, learned=None))

        assert sensor.native_value == "not_learned"
