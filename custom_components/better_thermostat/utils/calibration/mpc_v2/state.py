"""MPC v2 per-room runtime state and its persistence round-trip."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass
import logging
import math
from typing import NamedTuple, TypedDict

from ...stored_values import is_json_object, stored_float
from .controller import ControllerSnapshot, MpcV2Controller
from .io import MpcV2Output
from .params import MpcV2Params

_LOGGER = logging.getLogger(__name__)


class PlantSignature(NamedTuple):
    """The plant prior a controller was built with, rounded for comparison."""

    tau_room_min: float
    tau_rad_min: float
    gain_heater: float
    coupling_rad_room: float


class HeldChange(NamedTuple):
    """A change of the opening too small to send, and since when it is held."""

    opens: bool
    since: float


@dataclass
class MpcV2State:
    """Per-room runtime state — owned by the caller, persisted via the StateManager store."""

    controller: MpcV2Controller | None = None
    last_percent: float | None = None
    last_compute_ts: float = 0.0
    created_ts: float = 0.0
    # Signature of the plant prior used to construct the cached controller.
    # When the caller passes new MpcV2Params whose prior differs from this
    # signature (e.g. user switched preset), the controller is rebuilt so
    # the new prior actually takes effect.
    plant_signature: PlantSignature | None = None
    # Latched once the controller falls back to a hardcoded outdoor temperature;
    # used to throttle the WARN to one line per controller instance.
    outdoor_fallback_logged: bool = False
    # The target ``last_percent`` was sent for. ``None`` when the next opening
    # has to be sent whatever its change: on the first cycle, after a restart
    # and after a pause, which closed the valve.
    last_target_temperature: float | None = None
    held_change: HeldChange | None = None
    # A controller shared by a group of TRVs steps once per control cycle:
    # the cycle it stepped for, compared by identity, and the command that
    # step produced, which every further TRV of the group takes in that cycle.
    stepped_cycle: object | None = None
    cycle_output: MpcV2Output | None = None


def _plant_signature_of(params: MpcV2Params) -> PlantSignature:
    p = params.plant
    return PlantSignature(
        tau_room_min=round(p.tau_room_min, 3),
        tau_rad_min=round(p.tau_rad_min, 3),
        gain_heater=round(p.gain_heater, 4),
        coupling_rad_room=round(p.coupling_rad_room, 4),
    )


# Relative per-component drift below this fraction is absorbed without a
# controller rebuild: a rebuild would re-grid the plan for a change too small
# to matter. Preset switches move the signature far beyond this tolerance. A rebuild
# carries the observer state (Kalman, DOB, integral, governor, command
# history) over to the new controller.
_SIGNATURE_REL_TOL = 0.1


def plant_signature_differs(old: PlantSignature, new: PlantSignature) -> bool:
    """Return ``True`` when the plant prior moved enough to warrant a rebuild.

    Compares component-wise against :data:`_SIGNATURE_REL_TOL` relative to the
    build-time value ``old``. Because the stored signature stays anchored at
    the params the controller was built with, slow cumulative drift eventually
    crosses the tolerance and rebuilds exactly once.
    """
    return any(
        abs(n - o) > _SIGNATURE_REL_TOL * max(abs(o), 1e-9) for o, n in zip(old, new)
    )


class MpcV2Payload(TypedDict):
    """The persisted form of one live v2 state, as the store holds it."""

    last_percent: float | None
    last_compute_ts: float
    created_ts: float
    outdoor_fallback_logged: bool
    snapshot: Mapping[str, object]


def export_mpc_v2_state(state: MpcV2State) -> MpcV2Payload | None:
    """Return a JSON-serialisable snapshot of a single live v2 state.

    Returns ``None`` when the state has no controller yet — there is nothing
    worth persisting, so the caller skips the write.
    """
    if state.controller is None:
        return None
    return MpcV2Payload(
        last_percent=state.last_percent,
        last_compute_ts=state.last_compute_ts,
        created_ts=state.created_ts,
        outdoor_fallback_logged=state.outdoor_fallback_logged,
        snapshot=state.controller.export_snapshot().to_mapping(),
    )


def _stored_finite(
    payload: Mapping[str, object], name: str, key: str | None
) -> float | None:
    """Return the finite number *payload* holds under *name*, if it holds one.

    A missing value and a stored null return ``None`` silently. Anything
    else that is not a finite number returns ``None`` as well and is named,
    so the caller leaves the field at its default.
    """
    value = payload.get(name)
    if value is None:
        return None
    try:
        number = stored_float(value)
        # `float()` takes "NaN", "Infinity" and anything that overflows to
        # one, and an unusable field keeps its default. A non-finite command
        # or timestamp poisons every calculation that reads it afterwards,
        # so it goes down the same refusal path as an unreadable one.
        if not math.isfinite(number):
            raise ValueError(f"{name} is not finite: {value!r}")
    except TypeError, ValueError, OverflowError:
        # The field keeps the default a first start leaves there, so a value
        # the store lost is indistinguishable from one it never held unless
        # this line says so.
        _LOGGER.warning(
            "MPC v2 stored %s for %s is not a usable number, continuing without it",
            name,
            key or "an unnamed state entry",
            exc_info=True,
        )
        return None
    return number


def import_mpc_v2_state(
    payload: Mapping[str, object],
    params: MpcV2Params | None = None,
    *,
    key: str | None = None,
) -> MpcV2State:
    """Rehydrate a single live v2 state from a previously exported payload.

    A fresh ``MpcV2Controller`` is constructed and seeded via
    :meth:`MpcV2Controller.restore_snapshot`. When ``params`` is ``None`` the
    controller boots with defaults — the caller is expected to recompute soon
    after with the correct params.

    Parameters
    ----------
    payload : Mapping[str, object]
        the exported state to rehydrate
    params : MpcV2Params | None
        parameters for the rebuilt controller, defaults when None
    key : str | None
        names the state entry the payload belongs to, so a report about an
        unusable value can point at the room rather than at nothing

    Returns
    -------
    MpcV2State
        the rehydrated state, with any unusable field left at its default
    """
    state = MpcV2State()
    if (number := _stored_finite(payload, "last_percent", key)) is not None:
        state.last_percent = number
    if (number := _stored_finite(payload, "last_compute_ts", key)) is not None:
        state.last_compute_ts = number
    if (number := _stored_finite(payload, "created_ts", key)) is not None:
        state.created_ts = number
    # The fallback-WARN latch is per controller instance; restoring it keeps
    # the throttle intact across the export/import round-trip the dispatcher
    # performs every cycle (otherwise the WARN fires on every compute).
    state.outdoor_fallback_logged = bool(payload.get("outdoor_fallback_logged", False))
    snapshot = payload.get("snapshot")
    if not is_json_object(snapshot):
        return state
    effective_params = params or MpcV2Params()
    controller = MpcV2Controller(effective_params)
    try:
        snap = ControllerSnapshot.from_mapping(snapshot)
        if snap is not None:
            controller.restore_snapshot(snap)
        state.controller = controller
        # Record the prior the controller was built with so a later
        # preset/plant-prior change trips the rebuild guard in compute_mpc_v2.
        state.plant_signature = _plant_signature_of(effective_params)
    except Exception:
        # A snapshot that cannot be rehydrated means the stored state is
        # corrupt. The fallback is a fresh controller, which is also what a
        # first start produces — so the two are told apart by this line rather
        # than by the resulting state. The room re-learns from the default
        # instead of running on half-restored state.
        _LOGGER.warning(
            "MPC v2 controller state could not be restored, starting fresh",
            exc_info=True,
        )
    return state
