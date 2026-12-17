"""Integration tests for re-identification: adopt path, persistence, dispatch."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
import json
from types import SimpleNamespace
from typing import Any, override
from unittest.mock import AsyncMock, MagicMock, patch

from homeassistant.components.climate.const import HVACMode
import pytest

from custom_components.better_thermostat.calibration import _compute_mpc_v2_balance
from custom_components.better_thermostat.core.clock import FakeClock
from custom_components.better_thermostat.core.fsm.control_mode import ControlMode
from custom_components.better_thermostat.trv import Trv
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    PlantParams,
    ReidConfig,
    ReidSample,
    compute_mpc_v2,
    export_mpc_v2_state,
    import_mpc_v2_state,
    make_plant_prior,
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
from custom_components.better_thermostat.utils.state_manager import (
    MpcV2ReidData,
    RuntimeState,
    StateManager,
    _deserialize,
    _serialize,
    deserialize_mpc_v2_reid,
)
from tests.factories import trv_record

_REID = MpcV2ReidData(
    tau_room_minutes=333.0,
    gain_heater=3.0,
    fitted_ts=1000.0,
    rmse_prior_kelvin=0.4,
    rmse_fit_kelvin=0.1,
    n_segments=4,
)


def _make_manager() -> StateManager:
    """Build a StateManager with a mocked HA Store."""
    mock_hass = AsyncMock()
    with patch("custom_components.better_thermostat.utils.state_manager.Store"):
        return StateManager(mock_hass, "test_entry")


def _warm(mgr: StateManager, key: str, params: MpcV2Params) -> None:
    """Run one compute cycle so the manager holds a live controller."""
    state = mgr.get_mpc_v2_live(key, params)
    _out, state = compute_mpc_v2(
        MpcV2Input(
            key=key,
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
    mgr.set_mpc_v2_live(key, state)


# -- StateManager: adopt + persistence ---------------------------------------


def test_adopt_is_bumpless() -> None:
    """Adoption drops the live controller but carries its state across.

    The next live access must rebuild the controller with the new prior
    while restoring the previous command from the folded snapshot — the
    definition of a bumpless transfer.
    """
    mgr = _make_manager()
    _warm(mgr, "k", MpcV2Params())
    old = mgr.get_mpc_v2_live("k", MpcV2Params())
    assert old.controller is not None
    last_u_before = old.controller._last_u

    mgr.adopt_mpc_v2_reid("k", _REID)

    new_params = MpcV2Params()
    new_params.plant.tau_room_min = _REID.tau_room_minutes
    new_params.plant.gain_heater = _REID.gain_heater
    rebuilt = mgr.get_mpc_v2_live("k", new_params)
    assert rebuilt is not old
    assert rebuilt.controller is not None
    assert rebuilt.controller is not old.controller
    assert rebuilt.controller._last_u == last_u_before
    assert rebuilt.controller.plant_fine.params.tau_room_min == _REID.tau_room_minutes


def test_adopt_marks_dirty_and_result_readable() -> None:
    """The adopted result is stored, retrievable, and flagged for saving."""
    mgr = _make_manager()
    mgr.adopt_mpc_v2_reid("k", _REID)
    assert mgr.dirty is True
    stored = mgr.get_mpc_v2_reid("k")
    assert stored is not None
    assert stored.tau_room_minutes == 333.0


def test_reid_result_survives_serialization_round_trip() -> None:
    """serialize -> deserialize reproduces the persisted re-ID result."""
    mgr = _make_manager()
    mgr.adopt_mpc_v2_reid("k", _REID)
    raw = _serialize(mgr.state)
    restored = _deserialize(raw)
    assert restored.mpc_v2_reid["k"].tau_room_minutes == 333.0
    assert restored.mpc_v2_reid["k"].gain_heater == 3.0
    assert restored.mpc_v2_reid["k"].n_segments == 4


def test_deserialize_rejects_malformed_reid_payload() -> None:
    """Zero/garbage fitted components cannot seed a plant prior."""
    assert deserialize_mpc_v2_reid({"tau_room_min": 0.0, "gain_heater": 2.0}) is None
    assert deserialize_mpc_v2_reid({"tau_room_min": "junk"}) is None
    ok = deserialize_mpc_v2_reid({"tau_room_min": 300.0, "gain_heater": 2.5})
    assert ok is not None and ok.tau_room_minutes == 300.0


# -- Dispatcher wiring --------------------------------------------------------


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
    return SimpleNamespace(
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
            control_mode=SimpleNamespace(mode=ControlMode.OPTIMAL)
        ),
        device_name="BT_TEST",
        bt_hvac_mode=HVACMode.HEAT,
        heating_power=0.04,
        heat_loss_rate=0.02,
        outdoor_sensor_entity_id=None,
        weather_entity_id=None,
        hass=None,
        unique_id=None,
        state_mgr=_make_manager(),
        clock=FakeClock(monotonic_value=1_000_000.0),
        schedule_save_state=MagicMock(),
        is_removed=False,
    )


@pytest.mark.parametrize("key", ["bt:reid", "bt:climate.x:t21.0"])
def test_auto_ignores_a_stored_reid_result(key: str) -> None:
    """A fit an earlier version stored, under either key, leaves AUTO on Medium."""
    bt = _make_bt()
    bt.unique_id = "bt"
    bt.state_mgr.adopt_mpc_v2_reid(key, _REID)

    out, _ = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is not None
    live = next(iter(bt.state_mgr._mpc_v2_live.values()))
    assert live.controller is not None
    medium = make_plant_prior(MpcV2PlantPreset.MEDIUM_ROOM)
    assert live.controller.plant_fine.params == medium
    assert bt.state_mgr.get_mpc_v2_reid(key) == _REID
    assert bt.state_mgr._mpc_v2_reid_live == {}


def test_out_of_band_stored_prior_never_reaches_the_controller() -> None:
    """A store entry outside the band is dropped, and AUTO runs the Medium prior.

    Restored through the real ``_deserialize`` on a JSON round trip and read
    back by the dispatcher: the controller must run on the Medium prior and
    the valve must not sit on a rail, which is what a ``tau_room_min`` of
    5e-324 commands.
    """
    mgr = _make_manager()
    raw = _serialize(RuntimeState())
    raw["mpc_v2_reid"] = {
        "bt:reid": {
            "tau_room_min": 5e-324,
            "gain_heater": 3.0,
            "fitted_ts": 1000.0,
            "n_segments": 3,
            "rmse_prior_K": 0.5,
            "rmse_fit_K": 0.3,
            "flow_temperature": 65.0,
        }
    }
    mgr._state = _deserialize(json.loads(json.dumps(raw)))
    assert "bt:reid" not in mgr.state.mpc_v2_reid

    bt = _make_bt()
    bt.state_mgr = mgr
    out, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is not None
    live = next(iter(mgr._mpc_v2_live.values()))
    assert live.controller is not None
    assert live.controller.plant_fine.params.tau_room_min == 480.0
    assert 0.0 < bt.real_trvs["climate.x"].calibration_balance["valve_percent"] < 100.0


def test_explicit_preset_beats_reid_result() -> None:
    """A user-chosen preset is an opt-out: the re-ID result is ignored."""
    bt = _make_bt(preset=MpcV2PlantPreset.SMALL_ROOM)
    out, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is not None
    key = next(iter(bt.state_mgr._mpc_v2_live))
    bt.state_mgr.adopt_mpc_v2_reid(key, _REID)

    out, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is not None
    live = next(iter(bt.state_mgr._mpc_v2_live.values()))
    assert live.controller is not None
    assert live.controller.plant_fine.params.tau_room_min == 180.0  # small_room


def test_dispatch_does_not_identify_from_an_unconfirmed_recommendation() -> None:
    """The first command cannot enter re-ID before a write is confirmed."""
    bt = _make_bt()
    out, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is not None
    assert bt.state_mgr._mpc_v2_reid_live == {}


def test_fallback_episode_gap_splits_reid_segments() -> None:
    """A sampling pause longer than ``max_gap_s`` cuts the segment there.

    Skipping samples during a degraded episode leaves a time gap in the
    buffer; the segmenter breaks runs on gaps above ``ReidConfig.max_gap_s``,
    so the frozen episode can never bridge two transients into one.
    """
    from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
        extract_segments,
    )

    config = ReidConfig()
    spacing = 300.0
    samples: list[ReidSample] = []
    # First heat-up run: 10 samples over 2700 s, rising 1.8 K.
    for i in range(10):
        samples.append(
            ReidSample(
                t_s=i * spacing, T_room=19.0 + 0.2 * i, u_frac=0.8, T_outdoor=5.0
            )
        )
    # Degraded episode: no samples for longer than the gap threshold.
    gap_start = samples[-1].t_s
    resume = gap_start + config.max_gap_s + spacing
    # Second heat-up run after recovery.
    for i in range(10):
        samples.append(
            ReidSample(
                t_s=resume + i * spacing,
                T_room=20.0 + 0.2 * i,
                u_frac=0.8,
                T_outdoor=5.0,
            )
        )

    segments = extract_segments(samples, config)
    assert len(segments) == 2
    assert all(s.kind == "heatup" for s in segments)
    # Without the gap the same samples form one contiguous run.
    contiguous = [
        ReidSample(t_s=i * spacing, T_room=19.0 + 0.1 * i, u_frac=0.8, T_outdoor=5.0)
        for i in range(20)
    ]
    assert len(extract_segments(contiguous, config)) == 1


def test_dispatch_skips_sampling_for_explicit_preset() -> None:
    """Preset mode is a re-ID opt-out: no samples are collected."""
    bt = _make_bt(preset=MpcV2PlantPreset.LARGE_ROOM)
    out, _ = _compute_mpc_v2_balance(bt, "climate.x")
    assert out is not None
    assert bt.state_mgr._mpc_v2_reid_live == {}


# -- Fit scheduling -----------------------------------------------------------


class _FakeFuture:
    """Future double that resolves synchronously in add_done_callback."""

    def __init__(self, result: object) -> None:
        self._result = result

    def result(self) -> object:
        """Return the wrapped result."""
        return self._result

    def add_done_callback(self, cb) -> None:
        """Invoke the callback immediately with this future."""
        cb(self)


# The configuration a hass double carries: a metric system.
_METRIC_CONFIG = SimpleNamespace(units=SimpleNamespace(temperature_unit="°C"))


class _FakeHass:
    """hass double whose executor runs the job inline."""

    config = _METRIC_CONFIG

    def async_add_executor_job(self, func, *args: object) -> _FakeFuture:
        """Run ``func`` synchronously and hand back a resolved future."""
        return _FakeFuture(func(*args))


# -- Target-independent re-ID keying ------------------------------------------


def test_adopt_transfers_all_live_controllers_bumplessly() -> None:
    """Adoption folds and drops every cached live controller, not just one.

    The plant prior describes the room, so a controller cached under any
    target bucket is stale after adoption. Each one must take the
    bumpless rebuild path on its next activation: observer state carried
    over from the folded snapshot and the new prior's signature stamped,
    so ``compute_mpc_v2`` does not force a cold rebuild on the first
    cycle back in that bucket.
    """
    from custom_components.better_thermostat.utils.calibration.mpc_v2.state import (
        _plant_signature_of,
    )

    mgr = _make_manager()
    key_a = "uid:climate.x:t21.0"
    key_b = "uid:climate.x:t22.5"
    _warm(mgr, key_a, MpcV2Params())
    _warm(mgr, key_b, MpcV2Params())
    old_a = mgr.get_mpc_v2_live(key_a, MpcV2Params())
    old_b = mgr.get_mpc_v2_live(key_b, MpcV2Params())
    assert old_a.controller is not None and old_b.controller is not None
    last_u_a = old_a.controller._last_u
    last_u_b = old_b.controller._last_u

    mgr.adopt_mpc_v2_reid("uid:reid", _REID)

    assert mgr.get_mpc_v2_reid("uid:reid") is _REID
    assert mgr.get_mpc_v2_reid(key_a) is None

    new_params = MpcV2Params()
    new_params.plant.tau_room_min = _REID.tau_room_minutes
    new_params.plant.gain_heater = _REID.gain_heater
    for key, old, last_u in ((key_a, old_a, last_u_a), (key_b, old_b, last_u_b)):
        rebuilt = mgr.get_mpc_v2_live(key, new_params)
        assert rebuilt is not old
        assert rebuilt.controller is not None
        assert rebuilt.controller is not old.controller
        assert rebuilt.controller._last_u == last_u
        # The new prior's signature is stamped on the rebuilt state, so the
        # signature guard in compute_mpc_v2 keeps this controller (bumpless)
        # instead of discarding it for a cold rebuild.
        assert rebuilt.plant_signature == _plant_signature_of(new_params)


def test_adopt_under_shared_key_removes_legacy_bucket_entries() -> None:
    """Writing the shared key clears this uid's per-bucket result entries.

    The shared key wins every read, so bucket entries are dead weight;
    left in place they could only resurrect stale data through the
    legacy fallback if the shared entry ever disappeared. Entries of
    other uids are untouched.
    """
    mgr = _make_manager()
    legacy = MpcV2ReidData(
        tau_room_minutes=600.0, gain_heater=1.0, fitted_ts=100.0, n_segments=3
    )
    mgr.adopt_mpc_v2_reid("uid:climate.x:t21.0", legacy)
    mgr.adopt_mpc_v2_reid("uid:group:t19.0", legacy)
    mgr.adopt_mpc_v2_reid("other:climate.y:t20.0", legacy)

    mgr.adopt_mpc_v2_reid("uid:reid", _REID)

    assert mgr.get_mpc_v2_reid("uid:reid") is _REID
    assert mgr.get_mpc_v2_reid("uid:climate.x:t21.0") is None
    assert mgr.get_mpc_v2_reid("uid:group:t19.0") is None
    assert mgr.get_mpc_v2_reid("other:climate.y:t20.0") is legacy


def test_shared_reid_key_survives_serialization_round_trip() -> None:
    """The target-independent key persists and reloads like any other."""
    mgr = _make_manager()
    mgr.adopt_mpc_v2_reid("uid:reid", _REID)
    restored = _deserialize(_serialize(mgr.state))
    assert restored.mpc_v2_reid["uid:reid"].tau_room_minutes == 333.0


# -- Preset and compute failures ----------------------------------------------


def test_dispatch_reads_an_unknown_stored_preset_as_auto() -> None:
    """A preset this version does not know runs as AUTO, on the Medium prior."""
    bt = _make_bt(preset="retired_preset")
    bt.real_trvs["climate.x"].last_valve_percent = 37

    out, _ = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is not None
    live = next(iter(bt.state_mgr._mpc_v2_live.values()))
    assert live.controller is not None
    assert live.controller.plant_fine.params.tau_room_min == 480.0


def test_a_failed_compute_publishes_no_valve() -> None:
    bt = _make_bt()

    with patch(
        "custom_components.better_thermostat.calibration.compute_mpc_v2",
        side_effect=ValueError("boom"),
    ):
        out, supports_valve = _compute_mpc_v2_balance(bt, "climate.x")

    assert out is None
    assert supports_valve is False
    assert bt.real_trvs["climate.x"].calibration_balance is None


# -- Fit scheduling failures --------------------------------------------------


def _due_fit(bt: Any) -> tuple[str, Any]:
    """Dispatch once and fill the buffer so a fit is due; return key and runtime."""
    bt.real_trvs["climate.x"].last_valve_percent = 50
    _compute_mpc_v2_balance(bt, "climate.x")
    key = next(iter(bt.state_mgr._mpc_v2_reid_live))
    runtime = bt.state_mgr.get_mpc_v2_reid_runtime(key)
    runtime.buffer.samples.clear()
    for i in range(300):
        runtime.buffer.append(ReidSample(t_s=float(i * 300), T_room=20.0, u_frac=0.5))
    runtime.last_fit_attempt_ts = 0.0
    return key, runtime


class _RaisingFuture(_FakeFuture):
    """Future double whose job raised."""

    @override
    def result(self) -> object:
        """Raise what the job raised."""
        raise RuntimeError("fit crashed")


class _PendingFuture(_FakeFuture):
    """Future double that resolves only when the test says so."""

    def __init__(self, result: object) -> None:
        super().__init__(result)
        self._callbacks: list[Callable[[_FakeFuture], object]] = []

    @override
    def add_done_callback(self, cb) -> None:
        """Hold the callback until :meth:`resolve`."""
        self._callbacks.append(cb)

    def resolve(self) -> None:
        """Run the held callbacks, as the loop does once the job returns."""
        for cb in self._callbacks:
            cb(self)


# -- Missing state store ------------------------------------------------------


# -- Flow temperature ---------------------------------------------------------


def _live_controller(bt: Any) -> Any:
    """Return the one live MPC v2 controller the dispatch built."""
    (live,) = bt.state_mgr._mpc_v2_live.values()
    assert live.controller is not None
    return live.controller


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


def test_a_stored_fit_without_a_flow_temperature_was_fitted_under_the_default() -> None:
    """Results stored before the field existed were all fitted under 65 °C."""
    restored = deserialize_mpc_v2_reid(
        {"tau_room_min": 300.0, "gain_heater": 2.5, "fitted_ts": 1.0}
    )

    assert restored is not None
    assert restored.flow_temperature == DEFAULT_FLOW_TEMPERATURE


def test_the_recorded_flow_temperature_survives_a_restart() -> None:
    """The flow temperature of a fit is stored with it and read back."""
    mgr = _make_manager()
    mgr.adopt_mpc_v2_reid("k", replace(_REID, flow_temperature=38.5))

    restored = _deserialize(_serialize(mgr.state))

    assert restored.mpc_v2_reid["k"].flow_temperature == 38.5


def test_a_flow_temperature_change_never_rebuilds_a_running_controller() -> None:
    """The flow temperature is no part of the plant signature.

    A new flow temperature arrives with the entry reload an options change
    triggers, never on a running controller.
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
    _warm(mgr, "k", MpcV2Params())
    old = mgr.get_mpc_v2_live("k", MpcV2Params())
    assert old.controller is not None
    payload = export_mpc_v2_state(old)
    assert payload is not None

    reloaded = import_mpc_v2_state(
        payload, MpcV2Params(plant=PlantParams(T_water=40.0)), key="k"
    )

    assert reloaded.controller is not None
    assert reloaded.controller.plant_coarse.params.T_water == 40.0
    assert reloaded.controller.export_snapshot() == old.controller.export_snapshot()


# -- Paused learning ----------------------------------------------------------


def _accepted_outcome() -> Any:
    from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
        ReidFit,
        ReidOutcome,
    )

    return ReidOutcome(
        status="accepted",
        n_segments=4,
        n_samples=300,
        fit=ReidFit(
            tau_room_min=_REID.tau_room_minutes,
            gain_heater=_REID.gain_heater,
            rmse_prior_K=0.4,
            rmse_fit_K=0.1,
        ),
    )


def test_a_pause_shorter_than_the_gap_still_splits_the_segments() -> None:
    """No transient spans a pause, however short: its samples cut the run."""
    from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
        ReidBuffer,
        extract_segments,
    )

    config = ReidConfig()
    buffer = ReidBuffer()
    for i in range(20):
        buffer.append(
            ReidSample(
                t_s=i * 300.0,
                T_room=19.0 + 0.2 * i,
                u_frac=0.8,
                T_outdoor=5.0,
                learning_paused=i == 10,
            )
        )

    segments = extract_segments(buffer.samples, config)
    assert len(segments) == 2
    assert all(sample.t_s != 3000.0 for s in segments for sample in s.samples)
    unpaused = [replace(sample, learning_paused=False) for sample in buffer.samples]
    assert len(extract_segments(unpaused, config)) == 1


def test_a_paused_sample_inside_the_spacing_floor_marks_the_one_before() -> None:
    """A pause starting right after a sample still cuts the buffer there."""
    from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
        ReidBuffer,
    )

    buffer = ReidBuffer()
    buffer.append(ReidSample(t_s=0.0, T_room=20.0, u_frac=0.8, T_outdoor=5.0))
    buffer.append(ReidSample(t_s=10.0, T_room=20.0, u_frac=0.0, learning_paused=True))

    assert len(buffer.samples) == 1
    assert buffer.samples[0].learning_paused is True
