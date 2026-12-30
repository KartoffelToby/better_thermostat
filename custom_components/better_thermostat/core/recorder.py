"""Flight recorder: the last N decision tuples, exportable and replayable.

Because ``decide()`` is pure, recording ``(snapshot, state, desired)``
per cycle is enough to reproduce any decision offline: feed the
exported tuple back through the kernel and compare. The recorder keeps
a bounded ring buffer and serializes on export only.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping, Sequence
from dataclasses import asdict, dataclass, field, replace
from datetime import datetime, time, timedelta
import math
from typing import Final, NamedTuple, TypedDict

from .decide import KernelState, decide
from .desired import AnomalyCode, DesiredState, HeatingBlock, Suppression, TrvDesired
from .fsm.airing import (
    AiringClosed,
    AiringFinished,
    AiringPhase,
    AiringReason,
    AiringRunning,
    AiringState,
    HumiditySample,
)
from .fsm.anomaly import AnomalyState, FaultPhase, FaultSlot, TrvFaultState
from .fsm.boost import RunningBoost
from .fsm.control_mode import ControlMode, ControlModeState, PendingWindow
from .fsm.lifecycle import LifecyclePhase, LifecycleState
from .fsm.maintenance import (
    DUE_AT_FIRST_TICK,
    MaintenanceDue,
    MaintenanceIdle,
    MaintenanceRunning,
    MaintenanceState,
)
from .fsm.mode import ModeState
from .fsm.night_setback import (
    DEFAULT_NIGHT_SETBACK_PARAMS,
    NightSetbackState,
    SetbackChange,
    SetbackWindow,
    SupplyEpisode,
)
from .fsm.quiet_valve import QuietValve, ValveCorrection
from .fsm.reachability import ReachabilityState
from .fsm.window import WindowPhase, WindowState
from .snapshot import (
    HeatingReference,
    ObserverReading,
    Preset,
    ThermalEvidence,
    TrvReported,
    WorldSnapshot,
    parse_hvac_mode,
    parse_preset,
)

DEFAULT_CAPACITY = 50

type Json = str | int | float | bool | None | list[Json] | dict[str, Json]

# The dataclasses fed to ``_json_safe`` via ``asdict`` carry StrEnum
# members (HvacMode, ControlMode, the FSM phases, Suppression — all str
# subtypes, covered by ``str``) and nested mappings/sequences. Covariant
# container types let the wider ``asdict`` value unions flow in.
type _Recordable = (
    str
    | int
    | float
    | bool
    | None
    | datetime
    | time
    | Mapping[str, "_Recordable"]
    | Sequence["_Recordable"]
)


class DecisionRecord(NamedTuple):
    """One recorded decision: the inputs of ``decide()`` and its output."""

    snapshot: WorldSnapshot
    state: KernelState
    desired: DesiredState


class ExportedDecision(TypedDict):
    """JSON form of one :class:`DecisionRecord`."""

    snapshot: Json
    state: Json
    desired: Json


def _json_safe(value: _Recordable) -> Json:
    """Convert datetimes and times to ISO strings and drop non-finite numbers.

    Recurses through containers. NaN and infinities become ``None``:
    strict JSON has no representation for them, and a diagnostics
    download must stay parseable no matter what an upstream sensor fed
    into a recorded snapshot.
    """
    if isinstance(value, (datetime, time)):
        return value.isoformat()
    if isinstance(value, str):
        return value
    if isinstance(value, float) and not math.isfinite(value):
        return None
    if isinstance(value, Mapping):
        return {key: _json_safe(item) for key, item in value.items()}
    if isinstance(value, Sequence):
        return [_json_safe(item) for item in value]
    return value


def _dict_of(value: object) -> dict[str, Json]:
    if not isinstance(value, dict):
        raise ValueError(f"expected a mapping, got {type(value).__name__}")
    return value


def _list_of(value: Json) -> list[Json]:
    if not isinstance(value, list):
        raise ValueError(f"expected a list, got {type(value).__name__}")
    return value


def _str_of(value: object) -> str:
    if not isinstance(value, str):
        raise ValueError(f"expected a string, got {type(value).__name__}")
    return value


def _str_or_none(value: Json) -> str | None:
    if value is None:
        return None
    return _str_of(value)


def _bool_of(value: object) -> bool:
    if not isinstance(value, bool):
        raise ValueError(f"expected a bool, got {type(value).__name__}")
    return value


def _bool_or_none(value: Json) -> bool | None:
    if value is None:
        return None
    return _bool_of(value)


def _float_or_none(value: Json) -> float | None:
    if value is None:
        return None
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        raise ValueError(f"expected a number, got {type(value).__name__}")
    return float(value)


def _float_or_default(value: Json, default: float) -> float:
    """Read a required float, substituting ``default`` for null.

    The export path writes ``None`` wherever a recorded float was
    non-finite; a required-float field accepts that null on import so
    every exported entry stays replayable. Genuinely malformed input
    (strings, bools) still raises.
    """
    number = _float_or_none(value)
    return default if number is None else number


def _int_of(value: Json) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError(f"expected an integer, got {type(value).__name__}")
    return value


def _datetime_or_none(value: Json) -> datetime | None:
    if value is None:
        return None
    return _datetime_of(value)


def _datetime_of(value: Json) -> datetime:
    return datetime.fromisoformat(_str_of(value))


# Exported ``phase`` tag of each maintenance region class.
_MAINTENANCE_PHASE_TAGS: Final[Mapping[type[MaintenanceState], str]] = {
    MaintenanceIdle: "idle",
    MaintenanceDue: "due",
    MaintenanceRunning: "running",
}


def _maintenance_asdict(state: MaintenanceState) -> dict[str, _Recordable]:
    """Return the exported form of the maintenance region.

    The phase class is written as a ``phase`` tag. ``running_since`` and
    ``anomaly_run_pending`` are present for every phase: ``None`` outside
    RUNNING the one, ``False`` in it the other. So is
    ``waits_for_sleep_since``, ``None`` outside IDLE.

    Parameters
    ----------
    state : MaintenanceState
        The maintenance region to flatten.

    Returns
    -------
    dict
        Mapping with the keys ``phase``, ``next_due``, ``running_since``,
        ``last_anomaly_run_monotonic``, ``anomaly_run_pending`` and
        ``waits_for_sleep_since``.
    """
    running_since = (
        state.running_since if isinstance(state, MaintenanceRunning) else None
    )
    return {
        "phase": _MAINTENANCE_PHASE_TAGS[type(state)],
        "next_due": state.next_due,
        "running_since": running_since,
        "last_anomaly_run_monotonic": state.last_anomaly_run_monotonic,
        "anomaly_run_pending": (
            not isinstance(state, MaintenanceRunning) and state.anomaly_run_pending
        ),
        "waits_for_sleep_since": (
            state.waits_for_sleep_since if isinstance(state, MaintenanceIdle) else None
        ),
    }


def _anomaly_asdict(state: AnomalyState) -> dict[str, _Recordable]:
    """Return ``asdict``-equivalent output for an ``AnomalyState``."""
    return {
        "rapid_loss": asdict(state.rapid_loss),
        "parasitic_loss": asdict(state.parasitic_loss),
        "no_heat_delivery": asdict(state.no_heat_delivery),
        "missing_heat": asdict(state.missing_heat),
        "trvs": {entity_id: asdict(entry) for entity_id, entry in state.trvs.items()},
        "last_rapid_loss_monotonic": state.last_rapid_loss_monotonic,
    }


def _airing_asdict(state: AiringState) -> dict[str, _Recordable]:
    """Return the exported form of the airing region: its phase and its fields."""
    return {"phase": state.phase, **asdict(state)}


def _state_asdict(state: KernelState) -> dict[str, _Recordable]:
    """Return ``asdict``-equivalent output for a ``KernelState``.

    ``KernelState.reachability`` is a read-only ``MappingProxyType``,
    which :func:`dataclasses.asdict` cannot recurse into. The proxy is
    converted to a plain ``dict`` of ``asdict``-ed entries; the scalar
    fields are taken as they are, and every other field is a frozen region
    dataclass flattened by ``asdict``.

    Parameters
    ----------
    state : KernelState
        The kernel state to flatten into JSON-ready primitives.

    Returns
    -------
    dict
        Mapping of field name to its ``asdict`` representation.
    """
    return {
        "window": asdict(state.window),
        "door": asdict(state.door),
        "maintenance": _maintenance_asdict(state.maintenance),
        "lifecycle": asdict(state.lifecycle),
        "mode": asdict(state.mode),
        "boost": None if state.boost is None else asdict(state.boost),
        "control_mode": asdict(state.control_mode),
        "reachability": {
            entity_id: asdict(entry) for entity_id, entry in state.reachability.items()
        },
        "airing": _airing_asdict(state.airing),
        "anomaly": _anomaly_asdict(state.anomaly),
        "night_setback": asdict(state.night_setback),
        "quiet_valve": (
            None if state.quiet_valve is None else asdict(state.quiet_valve)
        ),
        "window_detection": state.window_detection,
        "anomaly_detection": state.anomaly_detection,
        "anomaly_suppression": state.anomaly_suppression,
        "last_control_monotonic": state.last_control_monotonic,
    }


@dataclass
class FlightRecorder:
    """Bounded ring buffer of decision tuples."""

    capacity: int = DEFAULT_CAPACITY
    _entries: deque[DecisionRecord] = field(default_factory=deque, repr=False)

    def __post_init__(self) -> None:
        """Validate the configured capacity and trim any over-capacity entries.

        Raises
        ------
        ValueError
            If ``capacity`` is negative, which would otherwise drain the
            buffer empty and raise ``IndexError`` on the next ``record``.
        """
        if self.capacity < 0:
            raise ValueError("capacity must be >= 0")
        # Re-create the deque with a structural bound so the capacity is
        # enforced by the container itself on every append.
        self._entries = deque(self._entries, maxlen=self.capacity)

    def record(
        self, snapshot: WorldSnapshot, state: KernelState, desired: DesiredState
    ) -> None:
        """Append one decision tuple; the oldest entry falls out at capacity.

        ``state`` must be the kernel state *before* the decision so that
        a replay reproduces the run exactly.

        ``KernelState`` is deeply immutable — every region is a frozen
        dataclass and ``reachability`` is a read-only mapping — so the
        recorded reference cannot be mutated by a later cycle and needs
        no defensive copy.
        """
        self._entries.append(DecisionRecord(snapshot, state, desired))

    def __len__(self) -> int:
        """Return the number of recorded tuples."""
        return len(self._entries)

    def export(self) -> list[ExportedDecision]:
        """Serialize the buffer to JSON-safe dicts (oldest first)."""
        return [
            ExportedDecision(
                snapshot=_json_safe(asdict(record.snapshot)),
                state=_json_safe(_state_asdict(record.state)),
                desired=_json_safe(asdict(record.desired)),
            )
            for record in self._entries
        ]


def _renamed_key(raw: dict[str, Json], key: str, earlier: str) -> Json:
    """Return ``raw[key]`` when present, or ``raw[earlier]`` when the export uses the earlier key."""
    return raw[key] if key in raw else raw[earlier]


def _observer_reading_of(raw: Json) -> ObserverReading | None:
    """Reconstruct an :class:`ObserverReading` from its exported form."""
    if raw is None:
        return None
    obs = _dict_of(raw)
    return ObserverReading(
        age_seconds=_float_or_default(obs["age_seconds"], 0.0),
        normalised_innovation=_float_or_default(obs["normalised_innovation"], 0.0),
        disturbance_kelvin_per_min=_float_or_default(
            obs["disturbance_kelvin_per_min"], 0.0
        ),
        disturbance_at_bound=_bool_of(obs["disturbance_at_bound"]),
        room_time_constant_minutes=_float_or_default(
            obs["room_time_constant_minutes"], 0.0
        ),
        disturbance_baseline_kelvin_per_min=_float_or_default(
            obs["disturbance_baseline_kelvin_per_min"], 0.0
        ),
        heating_reference=_heating_reference_of(obs.get("heating_reference")),
    )


def _heating_reference_of(raw: Json) -> HeatingReference | None:
    """Reconstruct a :class:`HeatingReference`; ``None`` in an earlier export."""
    if raw is None:
        return None
    reference = _dict_of(raw)
    return HeatingReference(
        disturbance_kelvin_per_min=_float_or_default(
            reference["disturbance_kelvin_per_min"], 0.0
        ),
        heating_shortfall_kelvin_per_min=_float_or_default(
            reference["heating_shortfall_kelvin_per_min"], 0.0
        ),
        commanded_valve_percent=_float_or_none(reference["commanded_valve_percent"]),
        learned=_bool_of(reference["learned"]),
    )


def _thermal_evidence_of(raw: Json) -> ThermalEvidence | None:
    """Reconstruct a :class:`ThermalEvidence` from its exported form."""
    if raw is None:
        return None
    evidence = _dict_of(raw)
    return ThermalEvidence(
        slope_residual_kelvin_per_min=_float_or_none(
            evidence.get("slope_residual_kelvin_per_min")
        ),
        slope_residual_sigma_kelvin_per_min=_float_or_none(
            evidence.get("slope_residual_sigma_kelvin_per_min")
        ),
        expected_passive_slope_kelvin_per_min=_float_or_none(
            evidence.get("expected_passive_slope_kelvin_per_min")
        ),
        observer=_observer_reading_of(evidence.get("observer")),
        # Absent from a recording made before the flag existed, which only
        # ever held residuals read as measured.
        slope_measured=evidence.get("slope_measured") is not False,
        room_rise_kelvin=_float_or_none(evidence.get("room_rise_kelvin")),
        cooling_residual_kelvin_per_min=_float_or_none(
            evidence.get("cooling_residual_kelvin_per_min")
        ),
        cooling_window_slope_kelvin_per_min=_float_or_none(
            evidence.get("cooling_window_slope_kelvin_per_min")
        ),
    )


def snapshot_from_dict(data: dict[str, Json]) -> WorldSnapshot:
    """Reconstruct a WorldSnapshot from its exported form."""
    trvs = {}
    for entity_id, raw_entry in _dict_of(data["trvs"]).items():
        raw = _dict_of(raw_entry)
        trvs[entity_id] = TrvReported(
            entity_id=_str_of(raw["entity_id"]),
            available=_bool_of(raw["available"]),
            # An export from before a TRV could be released on its own
            # carries no such key; none of its TRVs was.
            released=_bool_of(raw.get("released", False)),
            hvac_mode=parse_hvac_mode(_str_or_none(raw["hvac_mode"])),
            current_temperature=_float_or_none(raw["current_temperature"]),
            setpoint=_float_or_none(raw["setpoint"]),
            min_temp=_float_or_none(raw["min_temp"]),
            max_temp=_float_or_none(raw["max_temp"]),
            valve_max_opening=_float_or_none(raw["valve_max_opening"]),
            min_local_calibration=_float_or_none(
                _renamed_key(raw, "min_local_calibration", "local_calibration_min")
            ),
            max_local_calibration=_float_or_none(
                _renamed_key(raw, "max_local_calibration", "local_calibration_max")
            ),
            raw_temperature=_float_or_none(raw.get("raw_temperature")),
            valve_percent=_float_or_none(raw.get("valve_percent")),
            raw_temperature_slope_kelvin_per_min=_float_or_none(
                raw.get("raw_temperature_slope_kelvin_per_min")
            ),
            raw_temperature_drop_kelvin=_float_or_none(
                raw.get("raw_temperature_drop_kelvin")
            ),
        )
    now = _datetime_or_none(data["now"])
    if now is None:
        raise ValueError("snapshot export lacks a parseable 'now'")
    # The required floats accept the exporter's non-finite-to-null
    # mapping with per-field defaults: a nulled monotonic clock loads as
    # 0.0 (replay does not depend on clock alignment), a nulled heating
    # target as NaN (the target is never None, so the null stands for the
    # non-finite target the kernel decided on), a nulled tolerance
    # as 0.0 (no dead-band), a nulled solar intensity as 0.0 (no solar
    # contribution).
    return WorldSnapshot(
        now=now,
        now_monotonic=_float_or_default(data["now_monotonic"], 0.0),
        heat_target_temperature=_float_or_default(
            data["heat_target_temperature"], math.nan
        ),
        cool_target_temperature=_float_or_none(data["cool_target_temperature"]),
        hvac_mode=parse_hvac_mode(_str_or_none(data["hvac_mode"])),
        room_temperature=_float_or_none(data["room_temperature"]),
        room_temperature_filtered=_float_or_none(data["room_temperature_filtered"]),
        # An export carries the slope as temperature_slope or as temp_slope.
        temperature_slope=_float_or_none(
            data["temperature_slope"]
            if "temperature_slope" in data
            else data["temp_slope"]
        ),
        call_for_heat=_bool_of(data["call_for_heat"]),
        window_open=_bool_or_none(data.get("window_open")),
        preset_mode=parse_preset(_str_or_none(data["preset_mode"])),
        # An export from before the room could release its devices carries
        # no such key; its devices were never released.
        devices_released=_bool_of(data.get("devices_released", False)),
        tolerance=_float_or_default(data["tolerance"], 0.0),
        # An export from before Sleep could rest the valve carries no such
        # key; Sleep was controlled like any other preset.
        sleep_valve_tolerance_kelvin=_float_or_default(
            data.get("sleep_valve_tolerance_kelvin"), 0.0
        ),
        outdoor_temperature=_float_or_none(data["outdoor_temperature"]),
        is_day=_bool_of(data["is_day"]),
        solar_intensity=_float_or_default(data["solar_intensity"], 0.0),
        min_temp=_float_or_none(data["min_temp"]),
        max_temp=_float_or_none(data["max_temp"]),
        trvs=trvs,
        thermal_evidence=_thermal_evidence_of(data.get("thermal_evidence")),
    )


def _pending_window_of(control_mode: dict[str, Json]) -> PendingWindow | None:
    """Read the ladder's pending window from an exported ``control_mode``.

    The window is exported as one ``pending`` mapping. An export without
    that key carries it as ``down_pending_since``/``up_pending_since``
    plus an optional ``pending_target``. A window missing its start time
    (nulled by the exporter when non-finite) or its target loads as no
    window, which the ladder treats identically: the window restarts on
    the next observation.
    """
    if "pending" in control_mode:
        raw = control_mode["pending"]
        if raw is None:
            return None
        window = _dict_of(raw)
        since = _float_or_none(window["since"])
        if since is None:
            return None
        return PendingWindow(
            deeper=_bool_of(window["deeper"]),
            since=since,
            target=ControlMode(_str_of(window["target"])),
        )
    target = _str_or_none(control_mode.get("pending_target"))
    down_since = _float_or_none(control_mode.get("down_pending_since"))
    up_since = _float_or_none(control_mode.get("up_pending_since"))
    if down_since is not None and up_since is not None:
        raise ValueError("pending window runs in both directions")
    if target is None:
        return None
    if down_since is not None:
        return PendingWindow(deeper=True, since=down_since, target=ControlMode(target))
    if up_since is not None:
        return PendingWindow(deeper=False, since=up_since, target=ControlMode(target))
    return None


def _maintenance_of(raw: dict[str, Json]) -> MaintenanceState:
    """Read the maintenance region from its exported form.

    A start timestamp counts only alongside a RUNNING phase. A RUNNING
    phase without one loads as IDLE: with no age to measure it never
    blocked control, and IDLE is the consistent state that behaves the
    same way in ``decide()``.
    """
    phase = _str_of(raw["phase"])
    # An export taken before the region had a schedule carries none; such a
    # region was due at its first tick, which DUE_AT_FIRST_TICK keeps.
    next_due = _datetime_or_none(raw["next_due"])
    if next_due is None:
        next_due = DUE_AT_FIRST_TICK
    running_since = _float_or_none(raw["running_since"])
    last_anomaly_run_monotonic = _float_or_none(raw.get("last_anomaly_run_monotonic"))
    # An export taken before a deferred anomaly run was marked carries no flag.
    anomaly_run_pending = _bool_of(raw.get("anomaly_run_pending", False))
    match phase:
        case "idle":
            return MaintenanceIdle(
                next_due=next_due,
                last_anomaly_run_monotonic=last_anomaly_run_monotonic,
                anomaly_run_pending=anomaly_run_pending,
                # An export taken before a run could wait for Sleep has none.
                waits_for_sleep_since=_datetime_or_none(
                    raw.get("waits_for_sleep_since")
                ),
            )
        case "due":
            return MaintenanceDue(
                next_due=next_due,
                last_anomaly_run_monotonic=last_anomaly_run_monotonic,
                anomaly_run_pending=anomaly_run_pending,
            )
        case "running" if running_since is not None:
            return MaintenanceRunning(
                running_since=running_since,
                next_due=next_due,
                last_anomaly_run_monotonic=last_anomaly_run_monotonic,
            )
        case "running":
            return MaintenanceIdle(
                next_due=next_due, last_anomaly_run_monotonic=last_anomaly_run_monotonic
            )
    raise ValueError(f"unknown maintenance phase {phase!r}")


def _humidity_sample_of(value: Json) -> HumiditySample:
    """Read one humidity an airing remembers."""
    raw = _dict_of(value)
    return HumiditySample(
        seen_monotonic=_float_or_default(raw["seen_monotonic"], 0.0),
        absolute_humidity=_float_or_default(raw["absolute_humidity"], 0.0),
    )


def _airing_of(value: Json) -> AiringState:
    """Read the airing region from its exported form.

    An export from before the region existed carries none and loads as closed.
    """
    if value is None:
        return AiringClosed()
    raw = _dict_of(value)
    phase = AiringPhase(_str_of(raw["phase"]))
    if phase is AiringPhase.CLOSED:
        return AiringClosed()
    started_at = _datetime_of(raw["started_at"])
    if phase is AiringPhase.FINISHED:
        return AiringFinished(
            started_at=started_at,
            finished_at=_datetime_of(raw["finished_at"]),
            reason=AiringReason(_str_of(raw["reason"])),
        )
    return AiringRunning(
        started_at=started_at,
        started_monotonic=_float_or_default(raw["started_monotonic"], 0.0),
        start_temperature=_float_or_none(raw["start_temperature"]),
        start_temperature_reported_at=_datetime_or_none(
            raw["start_temperature_reported_at"]
        ),
        highest_humidity=(
            None
            if raw["highest_humidity"] is None
            else _humidity_sample_of(raw["highest_humidity"])
        ),
        humidity_samples=tuple(
            _humidity_sample_of(sample) for sample in _list_of(raw["humidity_samples"])
        ),
    )


def _slot_of(raw: Json) -> FaultSlot:
    """Reconstruct one :class:`FaultSlot` from its exported form."""
    slot = _dict_of(raw)
    return FaultSlot(
        phase=FaultPhase(_str_of(slot["phase"])),
        since=_float_or_none(slot["since"]),
        active_since=_float_or_none(slot["active_since"]),
    )


def _anomaly_of(raw: Json) -> AnomalyState:
    """Reconstruct an :class:`AnomalyState` from its exported form."""
    if raw is None:
        return AnomalyState()
    anomaly = _dict_of(raw)
    trvs = {}
    for entity_id, raw_entry in _dict_of(anomaly["trvs"]).items():
        entry = _dict_of(raw_entry)
        trvs[entity_id] = TrvFaultState(
            no_heat_delivery=_slot_of(entry["no_heat_delivery"]),
            valve_stuck_open=_slot_of(entry["valve_stuck_open"]),
        )
    return AnomalyState(
        rapid_loss=_slot_of(anomaly["rapid_loss"]),
        parasitic_loss=_slot_of(anomaly["parasitic_loss"]),
        no_heat_delivery=_slot_of(anomaly["no_heat_delivery"]),
        missing_heat=(
            _slot_of(anomaly["missing_heat"])
            if "missing_heat" in anomaly
            else FaultSlot()
        ),
        trvs=trvs,
        last_rapid_loss_monotonic=_float_or_none(anomaly["last_rapid_loss_monotonic"]),
    )


def _anomaly_codes_of(raw: Json) -> tuple[AnomalyCode, ...]:
    """Reconstruct a tuple of :class:`AnomalyCode` values from an exported list."""
    if raw is None:
        return ()
    if not isinstance(raw, list):
        raise ValueError("anomalies must be a list")
    return tuple(AnomalyCode(_str_of(item)) for item in raw)


def _trv_anomalies_of(raw: Json) -> dict[str, tuple[AnomalyCode, ...]]:
    """Reconstruct per-TRV anomaly codes from their exported mapping."""
    if raw is None:
        return {}
    return {
        entity_id: _anomaly_codes_of(codes)
        for entity_id, codes in _dict_of(raw).items()
    }


def _zoned_datetime_of(value: Json) -> datetime:
    """Read a datetime that carries its offset, so its local day is kept."""
    moment = datetime.fromisoformat(_str_of(value))
    if moment.tzinfo is None:
        raise ValueError(f"expected a datetime with an offset, got {moment!r}")
    return moment


def _setback_window_of(raw: Json) -> SetbackWindow | None:
    """Reconstruct a :class:`SetbackWindow`; one the region cannot learn raises."""
    if raw is None:
        return None
    window = _dict_of(raw)
    parsed = SetbackWindow(
        start=time.fromisoformat(_str_of(window.get("start"))),
        end=time.fromisoformat(_str_of(window.get("end"))),
        last_confirmed=_zoned_datetime_of(window.get("last_confirmed")),
    )
    longest = timedelta(minutes=DEFAULT_NIGHT_SETBACK_PARAMS.max_window_minutes)
    if not timedelta(0) < parsed.length <= longest:
        raise ValueError(f"expected a window of up to {longest}, got {parsed.length}")
    return parsed


def _supply_episodes_of(raw: Json) -> tuple[SupplyEpisode, ...]:
    """Reconstruct the closed supply episodes from their exported list."""
    if not isinstance(raw, list):
        raise ValueError(f"expected a list of episodes, got {type(raw).__name__}")
    return tuple(
        SupplyEpisode(
            start=_zoned_datetime_of(episode.get("start")),
            end=_zoned_datetime_of(episode.get("end")),
        )
        for episode in map(_dict_of, raw)
    )


def night_setback_from_mapping(value: object) -> NightSetbackState:
    """Read the night setback region from the form the recorder and the store write.

    Times are ISO strings; a datetime has to carry its offset, so the local
    day and time of day it stood for are kept. The store leaves out
    ``active_episode_start``, ``explained`` and ``change``: a missing key reads
    as its default, and a missing region as nothing learned.

    Parameters
    ----------
    value : object
        The exported region, or ``None``.

    Returns
    -------
    NightSetbackState
        The region the mapping describes.

    Raises
    ------
    ValueError
        If a present value has the wrong shape, or the window is longer than
        the region learns or has no length.
    """
    if value is None:
        return NightSetbackState()
    region = _dict_of(value)
    active = region.get("active_episode_start")
    change = region.get("change")
    return NightSetbackState(
        window=_setback_window_of(region.get("window")),
        episodes=_supply_episodes_of(region.get("episodes", [])),
        active_episode_start=None if active is None else _zoned_datetime_of(active),
        explained=_bool_of(region.get("explained", False)),
        change=None if change is None else SetbackChange(_str_of(change)),
    )


def _boost_of(raw: Json) -> RunningBoost | None:
    """Read the boost region from its exported form.

    ``None`` is no boost; an export from before the region existed carries
    none either.
    """
    if raw is None:
        return None
    boost = _dict_of(raw)
    started_at = _datetime_or_none(boost["started_at"])
    if started_at is None:
        raise ValueError("boost export lacks a parseable 'started_at'")
    return RunningBoost(
        started_at=started_at,
        preset_before=Preset(_str_of(boost["preset_before"])),
        was_below_target=_bool_of(boost["was_below_target"]),
    )


def _quiet_valve_of(raw: Json) -> QuietValve | None:
    """Read the quiet valve region from its exported form.

    ``None`` is a valve that does not rest; an export from before the region
    existed carries none either.
    """
    if raw is None:
        return None
    quiet = _dict_of(raw)
    set_at = _datetime_or_none(quiet["set_at"])
    if set_at is None:
        raise ValueError("quiet valve export lacks a parseable 'set_at'")
    correction = _str_or_none(quiet["correction"])
    return QuietValve(
        target_temperature=_float_or_default(quiet["target_temperature"], math.nan),
        set_at=set_at,
        set_at_monotonic=_float_or_default(quiet["set_at_monotonic"], 0.0),
        correction=None if correction is None else ValveCorrection(correction),
    )


def state_from_dict(data: dict[str, Json]) -> KernelState:
    """Reconstruct a KernelState from its exported form."""
    window = _dict_of(data["window"])
    door_raw = data.get("door")
    door = _dict_of(door_raw) if door_raw is not None else None
    maintenance = _dict_of(data["maintenance"])
    lifecycle = _dict_of(data["lifecycle"])
    mode = _dict_of(data["mode"])
    control_mode = _dict_of(data["control_mode"])
    reachability = {}
    for entity_id, raw_entry in _dict_of(data["reachability"]).items():
        raw = _dict_of(raw_entry)
        # An "online" key is derived from offline_since and ignored.
        reachability[entity_id] = ReachabilityState(
            offline_since=_float_or_none(raw["offline_since"]),
            retry_count=_int_of(raw["retry_count"]),
            retry_at=_float_or_none(raw["retry_at"]),
        )
    unavailable = control_mode["unavailable_sensors"]
    if not isinstance(unavailable, list):
        raise ValueError("unavailable_sensors must be a list")
    return KernelState(
        window=WindowState(
            phase=WindowPhase(_str_of(window["phase"])),
            pending_since=_float_or_none(window["pending_since"]),
        ),
        door=(
            WindowState(
                phase=WindowPhase(_str_of(door["phase"])),
                pending_since=_float_or_none(door["pending_since"]),
            )
            if door is not None
            else WindowState()
        ),
        maintenance=_maintenance_of(maintenance),
        lifecycle=LifecycleState(
            phase=LifecyclePhase(_str_of(lifecycle["phase"])),
            grace_until=_datetime_or_none(lifecycle["grace_until"]),
        ),
        mode=ModeState(
            hvac_mode=parse_hvac_mode(_str_or_none(mode["hvac_mode"]))
            or ModeState().hvac_mode,
            preset=parse_preset(_str_or_none(mode["preset"])),
        ),
        boost=_boost_of(data.get("boost")),
        control_mode=ControlModeState(
            mode=ControlMode(_str_of(control_mode["mode"])),
            unavailable_sensors=tuple(_str_of(item) for item in unavailable),
            degraded_since=_float_or_none(control_mode["degraded_since"]),
            pending=_pending_window_of(control_mode),
        ),
        reachability=reachability,
        airing=_airing_of(data.get("airing")),
        anomaly=_anomaly_of(data.get("anomaly")),
        night_setback=night_setback_from_mapping(data.get("night_setback")),
        quiet_valve=_quiet_valve_of(data.get("quiet_valve")),
        # An export without the flag was recorded with window detection on.
        window_detection=_bool_of(data.get("window_detection", True)),
        anomaly_detection=_bool_of(data.get("anomaly_detection", False)),
        anomaly_suppression=_bool_of(data.get("anomaly_suppression", False)),
        last_control_monotonic=_float_or_none(data["last_control_monotonic"]),
    )


def desired_from_dict(data: dict[str, Json]) -> DesiredState:
    """Reconstruct a DesiredState from its exported form."""
    trvs = {}
    for entity_id, raw_entry in _dict_of(data["trvs"]).items():
        raw = _dict_of(raw_entry)
        trvs[entity_id] = TrvDesired(
            entity_id=_str_of(raw["entity_id"]),
            hvac_mode=parse_hvac_mode(_str_or_none(raw["hvac_mode"])),
            setpoint=_float_or_none(raw["setpoint"]),
            valve_percent=_float_or_none(raw["valve_percent"]),
            calibration_offset=_float_or_none(raw["calibration_offset"]),
            suppression=(
                Suppression(_str_of(raw["suppression"]))
                if raw["suppression"] is not None
                else None
            ),
        )
    return DesiredState(
        call_for_heat=_bool_of(data["call_for_heat"]),
        trvs=trvs,
        devices_released=_bool_of(data.get("devices_released", False)),
        heating_blocked_by=(
            HeatingBlock(_str_of(data["heating_blocked_by"]))
            if data.get("heating_blocked_by") is not None
            else None
        ),
        anomalies=_anomaly_codes_of(data.get("anomalies")),
        trv_anomalies=_trv_anomalies_of(data.get("trv_anomalies")),
    )


def replay(entry: ExportedDecision) -> tuple[bool, DesiredState]:
    """Re-run one exported decision tuple through the kernel.

    Returns ``(matches, recomputed_desired)`` — ``matches`` is True when
    the kernel reproduces the recorded decision exactly. The recomputed
    decision is compared in its exported form, as the recorded one was
    exported: a non-finite value the kernel decides on reads as null on
    both sides.
    """
    snapshot = snapshot_from_dict(_dict_of(entry["snapshot"]))
    state = state_from_dict(_dict_of(entry["state"]))
    desired = _dict_of(entry["desired"])
    recorded = desired_from_dict(desired)
    recomputed, _ = decide(snapshot, state)
    exported = desired_from_dict(_dict_of(_json_safe(asdict(recomputed))))
    if "heating_blocked_by" not in desired:
        # An export from before the kernel named the block carries none, so
        # the block is left out of the comparison.
        recorded = replace(recorded, heating_blocked_by=exported.heating_blocked_by)
    return exported == recorded, recomputed
