"""Adapter that runs MPC v2 the way a room runs it, on AUTO or a room-size preset.

Each control cycle follows the order production runs it in, through the
production functions:

1. ``make_plant_prior`` for the room size; AUTO runs the Medium one.
2. The live controller state of the target's 0.5 °C bucket, keyed with
   ``bucket_tag_of`` as ``build_bucket_key`` keys it: a bucket seen for the
   first time starts cold, a bucket seen before resumes its own state.
3. ``compute_mpc_v2``.

With ``reid=True``, which Better Thermostat does not ship, the adapter
also re-identifies the room on AUTO with a single TRV, through the
functions of ``mpc_v2.reid``: ``build_reid_sample`` and the buffer
append, then ``claim_reid_fit``; a claimed fit runs ``run_reid_fit``
synchronously, and ``reid_result_from_outcome`` decides what is adopted.
An adopted fit replaces the room time constant and the heater gain of the
prior while ``reid_fits_flow`` accepts it for the plant model's flow
temperature. Adoption exports, drops and re-imports every bucket's state
with the next cycle's prior, as ``StateManager.adopt_mpc_v2_reid`` does.

The thermal learners a control cycle runs before the controller feed no
input of MPC v2, so the adapter leaves them out.

The monotonic clock the re-identification cadence runs on is the scenario
time plus ``monotonic_offset_seconds``: the host has been up for a week,
so the six-hour gate never holds back the first attempt, and the first
fit runs as soon as the buffer holds its minimum number of samples.

The other knobs switch single production elements off to price them;
with all of them at their defaults the adapter is the shipped
configuration.

This is benchmark-only code: never imported by production.
"""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, datetime, timedelta
from itertools import count
import math
from typing import Any, NamedTuple, override

from custom_components.better_thermostat.utils.calibration.mpc_v2 import (
    MpcV2Input,
    MpcV2Params,
    MpcV2PlantPreset,
    MpcV2State,
    compute_mpc_v2,
    export_mpc_v2_state,
    import_mpc_v2_state,
    make_plant_prior,
    run_reid_fit,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.controller import (
    MpcV2Controller,
)
from custom_components.better_thermostat.utils.calibration.mpc_v2.reid import (
    MpcV2ReidData,
    MpcV2ReidRuntime,
    ReidConfig,
    ReidOutcome,
    ReidSample,
    ReidStatus,
    build_reid_sample,
    claim_reid_fit,
    extract_segments,
    reid_fits_flow,
    reid_result_from_outcome,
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
    deserialize_mpc_v2_reid,
    write_mpc_v2_reid,
    write_mpc_v2_state,
)

from ..sensor import SensorParams
from .base import BenchmarkContext, BenchmarkOutput, ControlCycleGate, ControllerFamily
from .indirect_trv import IndirectTrvAdapter, IndirectTrvParams

# The wall clock at scenario time 0. An adopted fit is stamped with it; only
# differences between stamps matter.
SCENARIO_EPOCH = datetime(2026, 1, 5, tzinfo=UTC)

# How long the host has been running at scenario time 0, in seconds.
LONG_RUNNING_HOST_SECONDS = 7 * 86400.0

# Each adapter keys its states under its own unique id, so two adapters never
# share learned state.
_UNIQUE_ID_COUNTER = count()

# The entity id the states of the single TRV are keyed under.
_TRV_ENTITY_ID = "climate.bench_trv"


class LearningTracePoint(NamedTuple):
    """What the room had learned when one control cycle ran."""

    t: float
    tau_room_minutes: float
    gain_heater: float
    # The outcome of the fit this cycle ran, or None when it ran none.
    fit_status: ReidStatus | None
    bucket_tag: str


@dataclass(frozen=True)
class ReidAttempt:
    """One re-identification fit the thermostat ran, and why it ended as it did.

    Attributes
    ----------
    t_s : float
        Scenario seconds at which the fit ran.
    status : ReidStatus
        The fit's outcome; ``accepted`` is adopted.
    reason : str
        Why a fit was not accepted, empty for an accepted one.
    heatups, cooldowns : int
        The heat-up and cool-down segments cut from the buffer.
    longest_heating_minutes : float
        The longest run of samples with the valve at or above the heating
        threshold, closed window and an outdoor reading, in minutes; a
        heat-up segment needs ``ReidConfig.min_duration_s`` of it.
    longest_heating_rise_kelvin : float
        How far the room rose over that run.
    tau_room_min, gain_heater : float | None
        The fitted parameters, ``None`` when no fit ran.
    on_start_model : bool
        Whether the thermostat had adopted no fit yet, so the samples were
        recorded while MPC v2 ran the start model of its room size.
    """

    t_s: float
    status: ReidStatus
    reason: str
    heatups: int
    cooldowns: int
    longest_heating_minutes: float
    longest_heating_rise_kelvin: float
    tau_room_min: float | None
    gain_heater: float | None
    on_start_model: bool


def _longest_heating_run(
    samples: Sequence[ReidSample], config: ReidConfig
) -> tuple[float, float]:
    """Return the longest heating run's length in minutes and its rise in kelvin.

    A run is cut where ``extract_segments`` cuts one: at an open window, a
    paused or outdoor-less sample, a sample below the heating threshold and
    a gap above ``config.max_gap_s``.
    """
    best = (0.0, 0.0)
    run: list[ReidSample] = []
    for sample in [*samples, None]:
        heating = (
            sample is not None
            and not sample.window_open
            and not sample.learning_paused
            and sample.T_outdoor is not None
            and sample.u_frac >= config.u_heating_frac
        )
        if heating and run and sample is not None:
            if sample.t_s - run[-1].t_s <= config.max_gap_s:
                run.append(sample)
                continue
        if run and (minutes := (run[-1].t_s - run[0].t_s) / 60.0) > best[0]:
            best = (minutes, run[-1].T_room - run[0].T_room)
        run = [sample] if heating and sample is not None else []
    return best


def describe_reid_attempt(
    t_s: float,
    samples: Sequence[ReidSample],
    outcome: ReidOutcome,
    *,
    on_start_model: bool,
) -> ReidAttempt:
    """Return what one fit on ``samples`` saw and why it ended in ``outcome``.

    ``on_start_model`` says whether no fit had been adopted before this one.
    """
    config = ReidConfig()
    segments = extract_segments(list(samples), config)
    heatups = sum(1 for s in segments if s.kind == "heatup")
    cooldowns = len(segments) - heatups
    if outcome.status == "accepted":
        reason = ""
    elif outcome.status == "rejected":
        reason = "fit does not beat the prior on the holdout"
    elif outcome.n_segments < config.min_segments:
        reason = f"{outcome.n_segments} of {config.min_segments} segments"
    else:
        reason = "no heat-up before the holdout"
    minutes, rise = _longest_heating_run(samples, config)
    fit = outcome.fit
    return ReidAttempt(
        t_s=t_s,
        status=outcome.status,
        reason=reason,
        heatups=heatups,
        cooldowns=cooldowns,
        longest_heating_minutes=minutes,
        longest_heating_rise_kelvin=rise,
        tau_room_min=fit.tau_room_min if fit is not None else None,
        gain_heater=fit.gain_heater if fit is not None else None,
        on_start_model=on_start_model,
    )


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
    """Benchmark adapter for MPC v2 with the production learning around it."""

    name: str = "mpc_v2"
    family: ControllerFamily = "valve"

    def __init__(
        self,
        *,
        reid: bool = False,
        bucketed: bool = True,
        monotonic_offset_seconds: float = LONG_RUNNING_HOST_SECONDS,
        configure_flow_temperature: bool = False,
        direct_valve: bool = True,
        valve_position_reported: bool = True,
        preset: MpcV2PlantPreset = MpcV2PlantPreset.AUTO,
    ) -> None:
        """Build the adapter.

        Parameters
        ----------
        reid : bool
            Whether the room is re-identified on AUTO and an accepted fit
            adopted; not shipped. A room-size preset runs none.
        bucketed : bool
            Whether each 0.5 °C target bucket keeps its own controller
            state; without it one state follows every target.
        monotonic_offset_seconds : float
            The monotonic clock at scenario time 0.
        configure_flow_temperature : bool
            Whether the plant model takes the context's nominal flow
            temperature instead of the 65 °C production models.
        direct_valve : bool
            Whether Better Thermostat writes the valve itself, so the
            controller gets the applied opening. Production passes none for
            a TRV steered through its setpoint and for a group.
        valve_position_reported : bool
            Whether the opening the room saw is known, from a confirmed
            write or a reported position. A re-identification sample needs
            it; a group records none.
        preset : MpcV2PlantPreset
            The MPC v2 room size the thermostat is configured with; a
            preset other than AUTO names the row after itself.
        """
        self._preset = preset
        self._reid = reid and preset == MpcV2PlantPreset.AUTO
        self._bucketed = bucketed
        self._monotonic_offset_seconds = monotonic_offset_seconds
        self._configure_flow_temperature = configure_flow_temperature
        self._direct_valve = direct_valve
        self._valve_position_reported = valve_position_reported
        if preset != MpcV2PlantPreset.AUTO:
            self.name = f"{self.name}+{preset.value}"
        if configure_flow_temperature:
            self.name = f"{self.name}+flow_temperature"
        if self._reid:
            self.name = f"{self.name}+reid"
        self._unique_id = f"bench{next(_UNIQUE_ID_COUNTER)}"
        self._sensor_report_step: float | None = None
        self.reset()

    @classmethod
    def for_a_group(
        cls,
        *,
        preset: MpcV2PlantPreset = MpcV2PlantPreset.AUTO,
        configure_flow_temperature: bool = False,
    ) -> MpcV2ProductionAdapter:
        """Return MPC v2 as it ships for a room with several TRVs.

        Production passes a group's controller no applied valve and
        re-identifies no group; the state is still keyed per target bucket.
        """
        return cls(
            direct_valve=False,
            valve_position_reported=False,
            reid=False,
            preset=preset,
            configure_flow_temperature=configure_flow_temperature,
        )

    def as_group(self) -> MpcV2ProductionAdapter:
        """Return this row as production runs it for a room with several TRVs.

        The room size and the flow temperature carry over; the multi-TRV
        runner builds a group's controller through it. The row keeps its
        label: ``mpc_v2+reid`` runs a group as production does, without
        re-identification, and its results stay under its own label.
        """
        group = type(self).for_a_group(
            preset=self._preset,
            configure_flow_temperature=self._configure_flow_temperature,
        )
        group.name = self.name
        return group

    @classmethod
    def behind_setpoint(cls, params: IndirectTrvParams) -> IndirectTrvAdapter:
        """Return MPC v2 as it ships for a TRV steered through its setpoint.

        Production gives the controller no applied valve there; a reported
        valve position still feeds the re-identification samples.
        """
        return IndirectTrvAdapter(
            cls(
                direct_valve=False,
                valve_position_reported=params.reports_valve_position,
            ),
            params,
        )

    def reset(self, prior: dict[str, Any] | None = None) -> None:
        """Start a new thermostat, or restart one from a prior export.

        A restart keeps what production persists: the controller state of
        every bucket and the adopted re-identification, restored through the
        same readers. The sample buffer and the time of the last fit attempt
        live in memory only and start over.
        The record of fit attempts (:meth:`reid_attempts`) spans a restart.
        """
        self._held = None
        self._live: dict[str, MpcV2State] = {}
        self._stored: dict[str, MpcV2StateData] = {}
        self._reid_result: MpcV2ReidData | None = None
        self._reid_runtime = MpcV2ReidRuntime()
        self._monotonic_seconds = self._monotonic_offset_seconds
        self._trace: list[LearningTracePoint] = []
        # Buckets seen for the first time whose controller has not been built
        # yet, as on a cycle that starts with the window open.
        self._unseeded: set[str] = set()
        if prior:
            self._restore(prior)
        else:
            self._attempts: list[ReidAttempt] = []

    def _restore(self, prior: Mapping[str, Any]) -> None:
        stored = prior.get("mpc_v2")
        if isinstance(stored, Mapping):
            for key, raw in stored.items():
                if isinstance(key, str) and isinstance(raw, Mapping):
                    entry = deserialize_mpc_v2(raw, key=key)
                    if entry is not None:
                        self._stored[key] = entry
        reid_raw = prior.get("mpc_v2_reid")
        if isinstance(reid_raw, Mapping):
            self._reid_result = deserialize_mpc_v2_reid(reid_raw)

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

    def adopt_reid(self, result: MpcV2ReidData) -> None:
        """Adopt an accepted fit and hand every bucket over to the next prior."""
        for key in list(self._live):
            entry = _stored_entry(self._live.pop(key), key)
            if entry is not None:
                self._stored[key] = entry
        self._reid_result = result

    def _maybe_fit(
        self, params: MpcV2Params, t_s: float, wall_seconds: float
    ) -> ReidStatus | None:
        """Run a fit when one is due and adopt its result; return its outcome."""
        samples = claim_reid_fit(
            self._reid_runtime, now_seconds=self._monotonic_seconds, learning_held=False
        )
        if samples is None:
            return None
        prior = params.plant
        try:
            outcome = run_reid_fit(samples, prior)
        finally:
            self._reid_runtime.fit_inflight = False
        self._attempts.append(
            describe_reid_attempt(
                t_s, samples, outcome, on_start_model=self._reid_result is None
            )
        )
        result = reid_result_from_outcome(
            outcome, fitted_at_seconds=wall_seconds, flow_temperature=prior.T_water
        )
        if result is not None:
            self.adopt_reid(result)
        return outcome.status

    @override
    def _compute(self, ctx: BenchmarkContext) -> BenchmarkOutput:
        """Run one control cycle the way production runs it."""
        now = SCENARIO_EPOCH + timedelta(seconds=ctx.t)
        self._monotonic_seconds = ctx.t + self._monotonic_offset_seconds

        flow_temperature = (
            ctx.nominal_flow_temperature
            if self._configure_flow_temperature
            and ctx.nominal_flow_temperature is not None
            else DEFAULT_FLOW_TEMPERATURE
        )
        reid_result = self._reid_result
        plant = make_plant_prior(self._preset)
        if (
            self._reid
            and reid_result is not None
            and reid_fits_flow(reid_result, flow_temperature)
        ):
            plant = replace(
                plant,
                tau_room_min=reid_result.tau_room_minutes,
                gain_heater=reid_result.gain_heater,
            )
        if plant.T_water != flow_temperature:
            plant = replace(plant, T_water=flow_temperature)
        params = MpcV2Params(plant=plant)

        key = self._state_key(ctx.target_temperature)
        if key not in self._live and key not in self._stored:
            self._unseeded.add(key)
        state = self._live_state(key, params)
        applied_valve_percent = ctx.last_valve_percent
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
                outdoor_temperature=ctx.outdoor_temperature,
                applied_valve_percent=(
                    applied_valve_percent if self._direct_valve else None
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

        fit_status: ReidStatus | None = None
        if self._reid:
            sample = build_reid_sample(
                room_temperature=ctx.room_temperature,
                applied_valve_percent=(
                    applied_valve_percent if self._valve_position_reported else None
                ),
                trv_temperature=ctx.trv_temperature,
                outdoor_temperature=ctx.outdoor_temperature,
                learning_held=False,
                last_sample=None,
                read_time_seconds=lambda: self._monotonic_seconds,
                read_sensor_optimal=lambda: not ctx.room_from_trv,
                read_contact_open=lambda: ctx.window_open,
            )
            if sample is not None:
                self._reid_runtime.buffer.append(sample)
            fit_status = self._maybe_fit(params, ctx.t, now.timestamp())

        self._trace.append(
            LearningTracePoint(
                t=ctx.t,
                tau_room_minutes=plant.tau_room_min,
                gain_heater=plant.gain_heater,
                fit_status=fit_status,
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

    def reid_attempts(self) -> list[ReidAttempt]:
        """Return every fit this thermostat ran, a restart's included."""
        return list(self._attempts)

    def learning_trace(self) -> list[LearningTracePoint]:
        """Return what the room had learned at every control cycle so far."""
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
        """Return what production persists: bucket states and the fit."""
        stored = dict(self._stored)
        for key, live in self._live.items():
            entry = _stored_entry(live, key)
            if entry is not None:
                stored[key] = entry
        return {
            "mpc_v2": {key: dict(write_mpc_v2_state(d)) for key, d in stored.items()},
            "mpc_v2_reid": (
                dict(write_mpc_v2_reid(self._reid_result))
                if self._reid_result is not None
                else None
            ),
        }
