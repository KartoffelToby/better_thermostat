"""MPC v2 dispatch: preset resolution, compute failures, flow temperature, valve feedback."""

from __future__ import annotations

from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACMode
from homeassistant.core import State
from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.calibration import (
    _compute_mpc_v2_balance,
    _confirmed_valve_percent,
    _damped_outdoor_temperature,
)
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.core.outdoor import start_damping
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    PlantParams,
    compute_mpc_v2,
    export_mpc_v2_state,
    import_mpc_v2_state,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.state import (
    _plant_signature_of,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    DEFAULT_FLOW_TEMPERATURE,
)
from custom_components.better_thermostat.utils.const import (
    CalibrationMode,
    CalibrationOutput,
    MpcV2PlantPreset,
)
from custom_components.better_thermostat.utils.entry_schema import StoredChoice
from custom_components.better_thermostat.utils.state_manager import StateManager
from custom_components.better_thermostat.utils.weather import DampedSource
from tests.factories import NeverAiredRoom, make_entity_registry, trv_record


def _make_manager() -> StateManager:
    """Build a StateManager with a mocked HA Store."""
    with patch("custom_components.better_thermostat.utils.state_manager.Store"):
        return StateManager(AsyncMock(), "test_entry")


def _make_trv(entity_id: str, preset: StoredChoice) -> Trv:
    """Build a Trv configured for MPC v2 calibration with a given preset."""
    return trv_record(
        entity_id=entity_id,
        current_temperature=19.0,
        valve_max_opening=100.0,
        advanced={
            "calibration": CalibrationOutput.DIRECT_VALVE_BASED,
            "calibration_mode": CalibrationMode.MPC_V2_CALIBRATION,
            "mpc_v2_plant_preset": preset,
        },
        valve_position_writable=True,
        valve_position_entity="number.trv_valve",
        max_temp=30.0,
    )


def _make_bt(preset: StoredChoice = MpcV2PlantPreset.AUTO) -> Any:
    """Build a minimal BT-shaped namespace with a real StateManager."""
    return NeverAiredRoom(
        real_trvs={"climate.x": _make_trv("climate.x", preset)},
        heat_target_temperature=21.0,
        room_temperature=19.5,
        learning_held=False,
        tolerance=0.0,
        window_open=False,
        contact_open=False,
        call_for_heat=True,
        contact_sensed_open=False,
        kernel_state=SimpleNamespace(
            control_mode=SimpleNamespace(mode=ControlMode.OPTIMAL),
            quiet_valve=None,
            anomaly_detection=False,
            anomaly_suppression=False,
            anomaly=AnomalyState(),
        ),
        device_name="BT_TEST",
        bt_hvac_mode=HVACMode.HEAT,
        heating_power=0.04,
        heat_loss_rate=0.02,
        outdoor_sensor_entity_id=None,
        flow_sensor_entity_id=None,
        weather_entity_id=None,
        outdoor_source=DampedSource(),
        off_temperature=20.0,
        weather_source=DampedSource(),
        hass=None,
        unique_id=None,
        state_mgr=_make_manager(),
        anomaly_evidence=AnomalyEvidenceTracker(),
        clock=FakeClock(monotonic_value=1_000_000.0),
        schedule_save_state=MagicMock(),
        is_removed=False,
    )


def _live_controller(bt: Any) -> Any:
    """Return the one live MPC v2 controller the dispatch built."""
    (live,) = bt.state_mgr._mpc_v2_live.values()
    assert live.controller is not None
    return live.controller


def test_dispatch_reads_an_unknown_stored_preset_as_auto() -> None:
    """A preset this version does not know runs as AUTO, on the Medium prior."""
    bt = _make_bt(preset="retired_preset")
    bt.real_trvs["climate.x"].last_valve_percent = 37

    out, _ = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is not None
    assert _live_controller(bt).plant_fine.params.tau_room_min == 480.0


def test_a_failed_compute_publishes_no_valve() -> None:
    """A compute that raises leaves the TRV without a balance."""
    bt = _make_bt()

    with patch(
        "custom_components.better_thermostat.calibration.compute_mpc_v2",
        side_effect=ValueError("boom"),
    ):
        out, supports_valve = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is None
    assert supports_valve is False
    assert bt.real_trvs["climate.x"].calibration_balance is None


@pytest.mark.parametrize("preset", list(MpcV2PlantPreset))
@pytest.mark.parametrize("stored", [None, 40.0, "45"], ids=["absent", "number", "text"])
def test_the_controller_models_the_default_flow_temperature(
    preset: MpcV2PlantPreset, stored: object
) -> None:
    """Every room model runs on 65 °C, whatever flow temperature the TRV stores."""
    bt = _make_bt(preset)
    if stored is not None:
        bt.real_trvs["climate.x"].advanced["mpc_v2_flow_temperature"] = stored

    out, _ = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is not None
    controller = _live_controller(bt)
    assert controller.plant_coarse.params.T_water == DEFAULT_FLOW_TEMPERATURE
    assert controller.plant_fine.params.T_water == DEFAULT_FLOW_TEMPERATURE


def _with_flow_sensor(bt: Any, state: State | None) -> None:
    """Give ``bt`` a flow sensor whose state is ``state``."""
    bt.flow_sensor_entity_id = "sensor.flow"
    bt.hass = MagicMock()
    bt.hass.states.get.return_value = state
    bt.hass.data = {er.DATA_REGISTRY: make_entity_registry()}


@pytest.mark.parametrize(
    ("state", "unit"),
    [("51", "°C"), ("123.8", "°F"), ("324.15", "K")],
    ids=["celsius", "fahrenheit", "kelvin"],
)
def test_a_running_controller_follows_the_flow_sensor(state: str, unit: str) -> None:
    """A new reading reaches both plant models without a rebuild."""
    bt = _make_bt()
    _compute_mpc_v2_balance(bt, "climate.x")
    controller = _live_controller(bt)
    bt.state_mgr.flow_reference.mean = 41.0
    _with_flow_sensor(bt, State("sensor.flow", state, {"unit_of_measurement": unit}))

    _compute_mpc_v2_balance(bt, "climate.x")

    assert _live_controller(bt) is controller
    assert controller.plant_coarse.params.T_water == pytest.approx(87.0)
    assert controller.plant_fine.params.T_water == pytest.approx(87.0)


@pytest.mark.parametrize(
    "state", [None, State("sensor.flow", "unavailable")], ids=["missing", "unavailable"]
)
def test_a_flow_sensor_without_a_number_leaves_the_default(state: State | None) -> None:
    bt = _make_bt()
    bt.state_mgr.flow_reference.mean = 41.0
    _with_flow_sensor(bt, state)

    out, _ = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is not None
    controller = _live_controller(bt)
    assert controller.plant_coarse.params.T_water == DEFAULT_FLOW_TEMPERATURE


async def test_a_renamed_flow_sensor_keeps_its_mean_and_another_one_does_not(
    hass,
) -> None:
    registry = er.async_get(hass)
    first = registry.async_get_or_create("sensor", "test", "first")
    second = registry.async_get_or_create("sensor", "test", "second")
    celsius = {"unit_of_measurement": "°C"}
    hass.states.async_set(first.entity_id, "40", celsius)
    hass.states.async_set(second.entity_id, "60", celsius)
    bt = _make_bt()
    bt.hass = hass
    bt.flow_sensor_entity_id = first.entity_id
    _compute_mpc_v2_balance(bt, "climate.x")
    bt.state_mgr.flow_reference.mean = 45.0

    hass.states.async_remove(first.entity_id)
    registry.async_update_entity(first.entity_id, new_entity_id="sensor.renamed")
    hass.states.async_set("sensor.renamed", "40", celsius)
    # Until its reload the thermostat still reads the old entity id.
    _compute_mpc_v2_balance(bt, "climate.x")
    assert bt.state_mgr.flow_reference.mean == 45.0

    bt.flow_sensor_entity_id = "sensor.renamed"
    _compute_mpc_v2_balance(bt, "climate.x")
    assert bt.state_mgr.flow_reference.mean == 45.0

    bt.flow_sensor_entity_id = second.entity_id
    _compute_mpc_v2_balance(bt, "climate.x")
    assert bt.state_mgr.flow_reference.mean == 60.0


def test_a_flow_temperature_change_never_rebuilds_a_running_controller() -> None:
    """The flow temperature is no part of the plant signature.

    A flow sensor moves it on the running controller.
    """
    assert _plant_signature_of(
        MpcV2Params(plant=PlantParams(T_water=40.0))
    ) == _plant_signature_of(MpcV2Params(plant=PlantParams(T_water=65.0)))


def test_the_reload_after_a_flow_temperature_change_keeps_the_observer_state() -> None:
    """The controller rebuilt on reload models the new supply water.

    What the observer learned about the room, the Kalman estimate, the
    disturbance reading, the error integral, the governor and the command
    history, comes back from the snapshot the unload stored.
    """
    mgr = _make_manager()
    params = MpcV2Params()
    state = mgr.get_mpc_v2_live("k", params)
    _out, state = compute_mpc_v2(
        MpcV2Input(
            key="k",
            target_temperature=22.0,
            room_temperature=19.0,
            outdoor_temperature=5.0,
            heating_allowed=True,
            window_open=False,
        ),
        params,
        state=state,
        now=0.0,
    )
    mgr.set_mpc_v2_live("k", state)
    old = mgr.get_mpc_v2_live("k", params)
    assert old.controller is not None
    payload = export_mpc_v2_state(old)
    assert payload is not None

    reloaded = import_mpc_v2_state(
        payload, MpcV2Params(plant=PlantParams(T_water=40.0)), key="k"
    )

    assert reloaded.controller is not None
    assert reloaded.controller.plant_coarse.params.T_water == 40.0
    assert reloaded.controller.export_snapshot() == old.controller.export_snapshot()


@pytest.mark.parametrize(
    ("reported", "sent", "expected"),
    [
        (42.0, 10, 42.0),
        (None, 10, 10.0),
        ("junk", 25, 25.0),
        (float("nan"), 25, 25.0),
        (120.0, None, None),
        (None, None, None),
    ],
    ids=["reported", "sent", "unreadable", "nan", "out_of_range", "unknown"],
)
def test_the_valve_feedback_reads_the_first_usable_value(
    reported: Any, sent: Any, expected: float | None
) -> None:
    """The reported position wins; an unreadable one falls back to the sent one."""
    trv = _make_trv("climate.x", MpcV2PlantPreset.AUTO)
    trv.valve_position = reported
    trv.last_valve_percent = sent

    assert _confirmed_valve_percent(trv) == expected


def test_no_trv_has_no_valve_feedback() -> None:
    """Without a TRV record the valve input is unknown, not closed."""
    assert _confirmed_valve_percent(None) is None


def _outdoor_states(**temperatures: float | None) -> Any:
    """Build a hass stub with an outdoor sensor and a weather entity.

    ``None`` makes the entity unavailable.
    """
    states: dict[str, Any] = {}
    if "sensor" in temperatures:
        reading = temperatures["sensor"]
        states["sensor.outdoor"] = SimpleNamespace(
            state="unavailable" if reading is None else str(reading),
            attributes={"unit_of_measurement": "°C"},
        )
    if "weather" in temperatures:
        states["weather.home"] = SimpleNamespace(
            state="cloudy",
            attributes={
                "temperature": temperatures["weather"],
                "temperature_unit": "°C",
            },
        )
    return SimpleNamespace(states=SimpleNamespace(get=states.get))


def _bt_outdoors(
    *,
    sensor_damped: tuple[float, float] | None = None,
    weather_damped: tuple[float, float] | None = None,
    **temperatures: float | None,
) -> Any:
    """Build a BT with both outdoor sources; ``*_damped`` is (value, age in h)."""
    bt = _make_bt()
    bt.outdoor_sensor_entity_id = "sensor.outdoor"
    bt.weather_entity_id = "weather.home"
    bt.hass = _outdoor_states(**temperatures)
    now = bt.clock.utcnow().timestamp()
    for source, damped in (
        (bt.outdoor_source, sensor_damped),
        (bt.weather_source, weather_damped),
    ):
        if damped is not None:
            value, age_h = damped
            source.damping = start_damping(value, now - age_h * 3600.0)
    return bt


def test_mpc_v2_reads_the_sensor_once_the_summer_mode_is_removed() -> None:
    """The filter stands still from then on and must not outlive the weather."""
    bt = _bt_outdoors(sensor=-5.0, sensor_damped=(5.0, 1.0))
    bt.off_temperature = None

    assert _damped_outdoor_temperature(bt) == -5.0


@pytest.mark.parametrize(
    ("bt", "expected"),
    [
        pytest.param(
            _bt_outdoors(sensor=12.0, sensor_damped=(4.0, 0.0), weather=9.0),
            4.0,
            id="sensor",
        ),
        pytest.param(
            _bt_outdoors(
                sensor=None,
                sensor_damped=(4.0, 2.0),
                weather=9.0,
                weather_damped=(6.0, 0.0),
            ),
            6.0,
            id="weather-stands-in-for-the-sensor",
        ),
        pytest.param(_bt_outdoors(sensor=12.0), 12.0, id="nothing-damped-yet"),
        pytest.param(
            _bt_outdoors(sensor=None, sensor_damped=(4.0, 23.0)),
            4.0,
            id="sensor-gone-for-hours",
        ),
        pytest.param(
            _bt_outdoors(sensor=None, sensor_damped=(4.0, 25.0)),
            None,
            id="sensor-gone-for-over-a-day",
        ),
    ],
)
def test_mpc_v2_plans_with_the_outdoor_temperature_of_the_last_day(
    bt: Any, expected: float | None
) -> None:
    """A warm afternoon must not close the valve of a room whose walls are cold."""
    with patch(
        "custom_components.better_thermostat.calibration.compute_mpc_v2",
        wraps=compute_mpc_v2,
    ) as compute:
        _compute_mpc_v2_balance(bt, "climate.x")

    assert compute.call_args.args[0].outdoor_temperature == expected
