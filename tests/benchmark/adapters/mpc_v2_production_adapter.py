"""Adapter that runs MPC v2 the way a room runs it, on AUTO or a room-size preset.

Each control cycle follows the order production runs it in, through the
production functions:

1. ``make_plant_prior`` for the room size; AUTO runs the Medium one.
2. The live controller state of the target's 0.5 °C bucket, keyed with
   ``bucket_tag_of`` as ``build_bucket_key`` keys it: a bucket seen for the
   first time starts cold, a bucket seen before resumes its own state.
3. The outdoor temperature damped over a day, as the summer-mode decision
   keeps it.
4. ``compute_mpc_v2``.

The thermal learners a control cycle runs before the controller feed no
input of MPC v2, so the adapter leaves them out.

The other knobs switch single production elements off to price them;
with all of them at their defaults the adapter is the shipped
configuration.

This is benchmark-only code: never imported by production.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import replace
from itertools import count
import math
from typing import Any, NamedTuple, override

from custom_components.better_thermostat.core.outdoor import (
    DampedOutdoorTemperature,
    add_reading,
    damped_value_at,
)
from custom_components.better_thermostat.utils.calibration.flow_reference import (
    FlowReference,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    MpcV2PlantPreset,
    MpcV2State,
    compute_mpc_v2,
    export_mpc_v2_state,
    import_mpc_v2_state,
    make_plant_prior,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.controller import (
    MpcV2Controller,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.state import (
    MpcV2Payload,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2_internals.report_band import (
    REPORT_STEP_WINDOW,
)
from custom_components.better_thermostat.utils.calibration.plant_preset import (
    DEFAULT_FLOW_TEMPERATURE,
)
from custom_components.better_thermostat.utils.calibration.state_key import (
    StateKey,
    bucket_tag_of,
)
from custom_components.better_thermostat.utils.state_manager import (
    MpcV2StateData,
    deserialize_mpc_v2,
    write_flow_reference,
    write_mpc_v2_state,
)

from ..sensor import SensorParams
from .base import BenchmarkContext, BenchmarkOutput, ControlCycleGate, ControllerFamily
from .indirect_trv import IndirectTrvAdapter, IndirectTrvParams

# Each adapter keys its states under its own unique id, so two adapters never
# share learned state.
_UNIQUE_ID_COUNTER = count()

# The entity id the states of the single TRV are keyed under.
_TRV_ENTITY_ID = "climate.bench_trv"


class PlanTracePoint(NamedTuple):
    """The room model and target bucket one control cycle ran on."""

    t: float
    tau_room_minutes: float
    gain_heater: float
    bucket_tag: str


def _payload_of(data: MpcV2StateData) -> MpcV2Payload:
    """Return a stored entry in the form a live state is imported from."""
    return MpcV2Payload(
        last_percent=data.last_percent,
        last_compute_ts=data.last_compute_ts,
        created_ts=data.created_ts,
        outdoor_fallback_logged=data.outdoor_fallback_logged,
        snapshot=data.snapshot,
    )


def _stored_entry(state: MpcV2State, key: str) -> MpcV2StateData | None:
    """Return the entry the store would hold for a live state, if any."""
    exported = export_mpc_v2_state(state)
    if exported is None:
        return None
    return deserialize_mpc_v2(exported, key=key)


class MpcV2ProductionAdapter(ControlCycleGate):
    """Benchmark adapter for MPC v2 as production runs it."""

    name: str = "mpc_v2"
    family: ControllerFamily = "valve"

    def __init__(
        self,
        *,
        bucketed: bool = True,
        configure_flow_temperature: bool = False,
        direct_valve: bool = True,
        flow_sensor: bool = False,
        preset: MpcV2PlantPreset = MpcV2PlantPreset.AUTO,
    ) -> None:
        """Build the adapter.

        Parameters
        ----------
        bucketed : bool
            Whether each 0.5 °C target bucket keeps its own controller
            state; without it one state follows every target.
        configure_flow_temperature : bool
            Whether the plant model takes the context's nominal flow
            temperature instead of the 65 °C production models.
        direct_valve : bool
            Whether Better Thermostat writes the valve itself, so the
            controller gets the applied opening. Production passes none for
            a TRV steered through its setpoint and for a group.
        flow_sensor : bool
            Whether the thermostat has a flow temperature sensor. Not to be
            combined with ``configure_flow_temperature``.
        preset : MpcV2PlantPreset
            The MPC v2 room size the thermostat is configured with; a
            preset other than AUTO names the row after itself.
        """
        self._preset = preset
        self._bucketed = bucketed
        self._configure_flow_temperature = configure_flow_temperature
        self._direct_valve = direct_valve
        self._flow_sensor = flow_sensor
        if preset != MpcV2PlantPreset.AUTO:
            self.name = f"{self.name}+{preset.value}"
        if configure_flow_temperature:
            self.name = f"{self.name}+flow_temperature"
        if flow_sensor:
            self.name = f"{self.name}+flow_sensor"
        self._unique_id = f"bench{next(_UNIQUE_ID_COUNTER)}"
        self._sensor_report_step: float | None = None
        self._outdoor: DampedOutdoorTemperature | None = None
        self.reset()

    @classmethod
    def for_a_group(
        cls,
        *,
        preset: MpcV2PlantPreset = MpcV2PlantPreset.AUTO,
        configure_flow_temperature: bool = False,
        flow_sensor: bool = False,
    ) -> MpcV2ProductionAdapter:
        """Return MPC v2 as it ships for a room with several TRVs.

        Production passes a group's controller no applied valve; the state
        is still keyed per target bucket.
        """
        return cls(
            direct_valve=False,
            preset=preset,
            configure_flow_temperature=configure_flow_temperature,
            flow_sensor=flow_sensor,
        )

    def as_group(self) -> MpcV2ProductionAdapter:
        """Return this row as production runs it for a room with several TRVs.

        The room size and the flow temperature carry over; the multi-TRV
        runner builds a group's controller through it.
        """
        return type(self).for_a_group(
            preset=self._preset,
            configure_flow_temperature=self._configure_flow_temperature,
            flow_sensor=self._flow_sensor,
        )

    @classmethod
    def behind_setpoint(cls, params: IndirectTrvParams) -> IndirectTrvAdapter:
        """Return MPC v2 as it ships for a TRV steered through its setpoint.

        Production gives the controller no applied valve there.
        """
        return IndirectTrvAdapter(cls(direct_valve=False), params)

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        """Start a new thermostat, or restart one from a prior export.

        A restart keeps what production persists: the controller state of
        every bucket, restored through the same reader. The damped outdoor
        temperature carries over as well: production refills it from the
        recorder's history.
        """
        if not prior:
            self._outdoor = None
        self._held = None
        self._live: dict[str, MpcV2State] = {}
        self._flow_reference = FlowReference()
        self._stored: dict[str, MpcV2StateData] = {}
        self._trace: list[PlanTracePoint] = []
        # Buckets seen for the first time whose controller has not been built
        # yet, as on a cycle that starts with the window open.
        self._unseeded: set[str] = set()
        if prior:
            self._restore(prior)

    def _restore(self, prior: Mapping[str, Any]) -> None:
        stored = prior.get("mpc_v2")
        flow = prior.get("flow_reference")
        if isinstance(flow, Mapping):
            self._flow_reference = FlowReference.from_stored(
                flow["mean"], flow["observed_seconds"]
            )
        if isinstance(stored, Mapping):
            for key, raw in stored.items():
                if isinstance(key, str) and isinstance(raw, Mapping):
                    entry = deserialize_mpc_v2(raw, key=key)
                    if entry is not None:
                        self._stored[key] = entry

    def _state_key(self, target_temperature: float) -> str:
        """Return the key of the live state for ``target_temperature``."""
        bucket_tag = bucket_tag_of(target_temperature) if self._bucketed else None
        return str(StateKey(self._unique_id, _TRV_ENTITY_ID, bucket_tag))

    def _live_state(self, key: str, params: MpcV2Params) -> MpcV2State:
        """Return the live state for ``key``, rebuilt from its stored entry."""
        live = self._live.get(key)
        if live is None:
            stored = self._stored.get(key)
            live = (
                import_mpc_v2_state(_payload_of(stored), params, key=key)
                if stored is not None
                else MpcV2State()
            )
            self._live[key] = live
        return live

    @override
    def _compute(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Run one control cycle the way production runs it."""
        flow_temperature = (
            ctx.nominal_flow_temperature
            if self._configure_flow_temperature
            and ctx.nominal_flow_temperature is not None
            else DEFAULT_FLOW_TEMPERATURE
        )
        plant = make_plant_prior(self._preset)
        if plant.T_water != flow_temperature:
            plant = replace(plant, T_water=flow_temperature)
        params = MpcV2Params(plant=plant)

        self._outdoor = add_reading(self._outdoor, ctx.outdoor_temperature, ctx.t)
        outdoor_temperature = (
            ctx.outdoor_temperature
            if self._outdoor is None
            else damped_value_at(self._outdoor, ctx.t)
        )
        key = self._state_key(ctx.target_temperature)
        if key not in self._live and key not in self._stored:
            self._unseeded.add(key)
        state = self._live_state(key, params)
        out, state = compute_mpc_v2(
            MpcV2Input(
                key=key,
                target_temperature=ctx.target_temperature,
                room_temperature=ctx.room_temperature,
                trv_temperature=ctx.trv_temperature,
                window_open=ctx.window_open,
                heating_allowed=True,
                bt_name="benchmark",
                entity_id=_TRV_ENTITY_ID,
                outdoor_temperature=outdoor_temperature,
                flow_temperature=(
                    self._flow_reference.update(ctx.flow_temperature, ctx.t)
                    if self._flow_sensor
                    else None
                ),
                applied_valve_percent=(
                    ctx.last_valve_percent if self._direct_valve else None
                ),
                room_temperature_from_trvs=ctx.room_from_trv,
            ),
            params,
            state=state,
            now=ctx.t,
        )
        self._live[key] = state
        if key in self._unseeded and state.controller is not None:
            self._unseeded.discard(key)
            self._seed_report_band(state)

        self._trace.append(
            PlanTracePoint(
                t=ctx.t,
                tau_room_minutes=plant.tau_room_min,
                gain_heater=plant.gain_heater,
                bucket_tag=bucket_tag_of(ctx.target_temperature),
            )
        )
        if out is None:
            # ``compute_mpc_v2`` returns None for an open window or a missing
            # input; production then skips the MPC result for this cycle. The
            # benchmark has no fallback controller, so map it to a closed
            # valve, as the other MPC adapters do.
            return BenchmarkOutput(valve_percent=0.0, diagnostics={"early_exit": True})
        diagnostics = out.diagnostics
        return BenchmarkOutput(
            valve_percent=float(out.valve_percent),
            diagnostics={
                "tau_room_min": diagnostics.tau_room_min,
                "T_room_hat": diagnostics.T_room_hat,
                "D_hat_K_per_min": diagnostics.D_hat_K_per_min,
                "bucket": key,
            },
        )

    def controller_for(self, target_temperature: float) -> MpcV2Controller | None:
        """Return the live controller of ``target_temperature``'s bucket, if any."""
        live = self._live.get(self._state_key(target_temperature))
        return live.controller if live is not None else None

    def plan_trace(self) -> list[PlanTracePoint]:
        """Return the room model and bucket of every control cycle so far."""
        return list(self._trace)

    def adopt_sensor(self, sensor: SensorParams) -> None:
        """Start every bucket with the sensor's reporting threshold learned.

        Not shipped: a new installation starts with nothing learned. The
        report band of each new bucket is filled once its controller is built,
        which a cycle with the window open does not do, with the smallest
        step the sensor reports, the first multiple of the resolution that
        reaches the threshold.
        """
        threshold, resolution = sensor.report_threshold_K, sensor.resolution_K
        if resolution > 0.0:
            multiples = max(1, math.ceil(threshold / resolution - 1e-9))
            self._sensor_report_step = round(multiples * resolution, 6)
        else:
            self._sensor_report_step = threshold

    def _seed_report_band(self, state: MpcV2State) -> None:
        step = self._sensor_report_step
        if step is not None and state.controller is not None:
            state.controller.report_band.restore(None, [step] * REPORT_STEP_WINDOW)

    def export_state(self) -> dict[str, Any]:
        """Return what production persists: the bucket states and the flow mean."""
        stored = dict(self._stored)
        for key, live in self._live.items():
            entry = _stored_entry(live, key)
            if entry is not None:
                stored[key] = entry
        return {
            "mpc_v2": {key: dict(write_mpc_v2_state(d)) for key, d in stored.items()},
            "flow_reference": dict(write_flow_reference(self._flow_reference)),
        }
