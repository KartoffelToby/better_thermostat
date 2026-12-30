"""Decision kernel of Better Thermostat.

``decide(snapshot, state)`` maps one immutable observation onto the
desired state of every TRV — the precedence cascade as a single pure
function. It performs no IO and reads no clocks; time arrives inside
the snapshot.

The cascade (top wins):

1. Release — while the user has the room's devices released, nothing is
   commanded and the intent says so, so the shell leaves the cooler and
   the learners alone as well. A room whose TRVs are each released on
   their own commands no TRV either, but keeps its cooler.
2. Lifecycle gate — while startup or valve maintenance runs, nothing is
   commanded.
3. Mode — OFF turns every TRV off.
4. Window/Door — an open window or door turns every TRV off without
   touching the mode, as long as window detection is on.
5. Call for heat — without heat demand every TRV is turned off.
6. Heating — every addressed TRV is asked to heat towards the room
   target. Under the ladder's HOLD rung no calibration runs; the intent
   carries the raw user target (passthrough) so the device stays locked
   on the last known target with the safety hull's frost floor. The
   calibrated numbers (setpoint corrections, offsets, valve
   percentages) are computed in the shell by the calibration
   strategies.

Reachability is an address filter applied across the cascade rather than
a tier of it: an unreachable TRV is dropped from the addressed set and
receives no intent, except while boost heating is active (boost keeps
commanding so the TRV catches up the moment it returns). A TRV the user
released on its own is dropped the same way, boost or not.

Neither half of the control-mode region branches the cascade: the
degraded annunciation (unavailable optional sensors) is bookkeeping, and
the ladder rung is read by the shell, which picks the calibration
strategy from it. The kernel emits the same heating intent either way —
under HOLD the shell simply passes the raw target through uncalibrated.

Every tier above the heating rung names itself in the desired state's
``heating_blocked_by``; the heating rung leaves it None.
"""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType

from .desired import (
    SUPPRESSION_BLOCKS,
    DesiredState,
    HeatingBlock,
    Suppression,
    TrvDesired,
)
from .fsm.airing import AiringClosed, AiringState
from .fsm.anomaly import (
    DEFAULT_ANOMALY_PARAMS,
    AnomalyState,
    step as anomaly_step,
    visible_codes as anomaly_visible_codes,
)
from .fsm.boost import RunningBoost
from .fsm.control_mode import ControlMode, ControlModeState
from .fsm.lifecycle import LifecyclePhase, LifecycleState, tick as lifecycle_tick
from .fsm.maintenance import DUE_AT_FIRST_TICK, MaintenanceIdle, MaintenanceState
from .fsm.mode import ModeState
from .fsm.night_setback import NightSetbackState, step as night_setback_step
from .fsm.quiet_valve import QuietValve, step as quiet_valve_step
from .fsm.reachability import ReachabilityState, step as reachability_step
from .fsm.window import WindowState
from .snapshot import HvacMode, Preset, WorldSnapshot


@dataclass(frozen=True)
class KernelState:
    """Aggregate controller-side state threaded through ``decide()``.

    Immutable like the regions it aggregates: every update goes through
    ``dataclasses.replace``, so a state value can be recorded, compared
    and replayed without defensive copies.

    The regions are authoritative: ``decide()`` branches on them, not on
    the mirrored snapshot flags (those remain pure observations for the
    flight recorder and annunciation).

    Two regions are persisted across restarts. The night setback learns
    over days and persists via the StateManager. The boost comes back from
    the entity's attributes, as the active preset does, because no
    observation tells when it started. The others are re-derived from live
    observations: lifecycle through the startup sequence,
    window/door/maintenance/mode from the first events, and the ladder and
    reachability within one debounce window. Controller state with learning
    value (PID/TPI/MPC, thermal stats, filters) persists via the
    StateManager, never through entity attributes.

    The night setback steps only while ``anomaly_detection`` is on, as
    the anomaly region does; off, both stand empty.

    ``window_detection`` is no region but the user's switch over the
    window/door tier: off, neither region reaches the control law. The
    regions keep tracking their sensors either way, so learning still
    sees an open window. The switch entity restores the flag across
    restarts.

    ``airing`` tells the user when an open window has done its work.
    ``decide()`` does not read it.

    ``quiet_valve`` is the setting the valve rests on while Sleep heats the
    room. ``decide()`` steps it and the shell reads it, as it reads the
    ladder rung: the intent stays the heating intent either way.
    """

    window: WindowState = field(default_factory=WindowState)
    door: WindowState = field(default_factory=WindowState)
    maintenance: MaintenanceState = field(
        default_factory=lambda: MaintenanceIdle(next_due=DUE_AT_FIRST_TICK)
    )
    lifecycle: LifecycleState = field(default_factory=LifecycleState)
    mode: ModeState = field(default_factory=ModeState)
    boost: RunningBoost | None = None
    control_mode: ControlModeState = field(default_factory=ControlModeState)
    reachability: Mapping[str, ReachabilityState] = field(default_factory=dict)
    airing: AiringState = field(default_factory=AiringClosed)
    anomaly: AnomalyState = field(default_factory=AnomalyState)
    night_setback: NightSetbackState = field(default_factory=NightSetbackState)
    quiet_valve: QuietValve | None = None
    window_detection: bool = True
    anomaly_detection: bool = False
    anomaly_suppression: bool = False
    # Watchdog heartbeat: monotonic time of the last completed control pass.
    last_control_monotonic: float | None = None

    def __post_init__(self) -> None:
        """Freeze the reachability mapping so the invariant holds at runtime.

        ``@dataclass(frozen=True)`` only blocks attribute reassignment;
        wrapping the dict in a :class:`~types.MappingProxyType` also
        prevents in-place mutation, keeping every update on the
        ``dataclasses.replace`` path.
        """
        object.__setattr__(
            self, "reachability", MappingProxyType(dict(self.reachability))
        )


def running_kernel_state() -> KernelState:
    """Return a KernelState for an entity that has finished starting up.

    Convenience for tests and tooling; the live entity reaches this
    state through the lifecycle region's startup transitions.
    """
    return KernelState(
        lifecycle=LifecycleState(phase=LifecyclePhase.RUNNING),
        mode=ModeState(hvac_mode=HvacMode.HEAT),
    )


def is_boost_heating(snapshot: WorldSnapshot) -> bool:
    """Return whether boost heating is currently demanded.

    Parameters
    ----------
    snapshot : WorldSnapshot
        Immutable observation of the world to evaluate.

    Returns
    -------
    bool
        ``True`` while the boost preset is active and the room temperature
        is below the target, ``False`` otherwise.
    """
    return (
        snapshot.preset_mode == Preset.BOOST
        and snapshot.room_temperature is not None
        and snapshot.room_temperature < snapshot.heat_target_temperature
    )


def _addressed(snapshot: WorldSnapshot) -> list[str]:
    """Entity ids of every TRV that should be commanded at all.

    Unreachable TRVs are skipped so the shell does not write into the
    void — unless boost heating is active, which keeps commanding. A
    released TRV is the user's and is skipped even under boost.
    """
    boost = is_boost_heating(snapshot)
    return [
        entity_id
        for entity_id, trv in snapshot.trvs.items()
        if not trv.released and (trv.available or boost)
    ]


def _with_mode(
    entity_ids: list[str], hvac_mode: HvacMode, suppression: Suppression | None = None
) -> dict[str, TrvDesired]:
    """Build one intent per TRV carrying ``hvac_mode``."""
    return {
        entity_id: TrvDesired(
            entity_id=entity_id, hvac_mode=hvac_mode, suppression=suppression
        )
        for entity_id in entity_ids
    }


def suspected_window_suppresses(state: KernelState, now_monotonic: float) -> bool:
    """Return whether a suspected open window keeps the room unheated.

    The rapid-loss finding suppresses heating only while it gates: once it
    has run for its liveness bound it stays visible as ``EXPIRED`` and the
    room is heated again, so a finding that never ends cannot leave a room
    cold for good.

    Parameters
    ----------
    state : KernelState
        Kernel state carrying the anomaly region and the user's two switches.
    now_monotonic : float
        Monotonic time the liveness bound is checked against.

    Returns
    -------
    bool
        ``True`` while anomaly detection and its suppression are on and the
        rapid-loss finding gates.
    """
    return (
        state.anomaly_detection
        and state.anomaly_suppression
        and state.anomaly.rapid_loss.is_gating(
            now_monotonic, DEFAULT_ANOMALY_PARAMS.rapid_loss_liveness_seconds
        )
    )


def _pre_anomaly_block(
    snapshot: WorldSnapshot, state: KernelState
) -> HeatingBlock | None:
    """Return the heating block before stepping the anomaly region."""
    if snapshot.devices_released or (
        snapshot.trvs and all(trv.released for trv in snapshot.trvs.values())
    ):
        return HeatingBlock.DEVICES_RELEASED
    if state.lifecycle.startup_running:
        return HeatingBlock.STARTUP
    if state.maintenance.is_blocking(snapshot.now_monotonic):
        return HeatingBlock.VALVE_MAINTENANCE
    if state.mode.hvac_mode == HvacMode.OFF:
        return HeatingBlock.HVAC_OFF
    if state.window_detection and (
        state.window.effective_open or state.door.effective_open
    ):
        return HeatingBlock.WINDOW if state.window.effective_open else HeatingBlock.DOOR
    if suspected_window_suppresses(state, snapshot.now_monotonic):
        return HeatingBlock.SUSPECTED_WINDOW
    if not snapshot.call_for_heat:
        return HeatingBlock.NO_CALL_FOR_HEAT
    return None


def _cascade_desired(
    snapshot: WorldSnapshot, state: KernelState, addressed: list[str]
) -> DesiredState:
    """Evaluate the precedence cascade before attaching anomaly diagnostics."""
    if snapshot.devices_released:
        # Release: the devices are the user's. The regions above keep
        # tracking, so the cycle after the release decides on what holds
        # by then.
        return DesiredState(
            call_for_heat=snapshot.call_for_heat,
            devices_released=True,
            heating_blocked_by=HeatingBlock.DEVICES_RELEASED,
        )

    if snapshot.trvs and all(trv.released for trv in snapshot.trvs.values()):
        # Every TRV is released on its own: none is commanded, as with the
        # room released, but the cooler is no TRV and stays under control.
        return DesiredState(
            call_for_heat=snapshot.call_for_heat,
            heating_blocked_by=HeatingBlock.DEVICES_RELEASED,
        )

    # Lifecycle gate: no intent while starting up, and maintenance pre-empts
    # control entirely (it owns the valves). A maintenance run that exceeded
    # its maximum runtime stops blocking — the region's liveness invariant.
    gate = None
    if state.lifecycle.startup_running:
        gate = HeatingBlock.STARTUP
    elif state.maintenance.is_blocking(snapshot.now_monotonic):
        gate = HeatingBlock.VALVE_MAINTENANCE
    if gate is not None:
        return DesiredState(
            call_for_heat=snapshot.call_for_heat, heating_blocked_by=gate
        )

    if state.mode.hvac_mode == HvacMode.OFF:
        return DesiredState(
            call_for_heat=False,
            trvs=_with_mode(addressed, HvacMode.OFF),
            heating_blocked_by=HeatingBlock.HVAC_OFF,
        )

    if state.window_detection and (
        state.window.effective_open or state.door.effective_open
    ):
        # An open window or door turns every TRV off without touching the
        # mode. Both regions debounce independently; the window reason wins
        # the annunciation when both are open. With window detection off the
        # tier is masked and control falls through to the heat demand.
        suppression = (
            Suppression.WINDOW if state.window.effective_open else Suppression.DOOR
        )
        return DesiredState(
            call_for_heat=snapshot.call_for_heat,
            trvs=_with_mode(addressed, HvacMode.OFF, suppression),
            heating_blocked_by=SUPPRESSION_BLOCKS[suppression],
        )

    if suspected_window_suppresses(state, snapshot.now_monotonic):
        return DesiredState(
            call_for_heat=snapshot.call_for_heat,
            trvs=_with_mode(addressed, HvacMode.OFF, Suppression.SUSPECTED_WINDOW),
            heating_blocked_by=SUPPRESSION_BLOCKS[Suppression.SUSPECTED_WINDOW],
        )

    if not snapshot.call_for_heat:
        return DesiredState(
            call_for_heat=False,
            trvs=_with_mode(addressed, HvacMode.OFF, Suppression.NO_CALL_FOR_HEAT),
            heating_blocked_by=SUPPRESSION_BLOCKS[Suppression.NO_CALL_FOR_HEAT],
        )

    # Heating rung. Under the ladder's HOLD rung no usable temperature
    # exists, so no calibration runs — but the intent still carries the
    # raw user target (passthrough): the device setpoint stays locked on
    # the last known target, re-sent if the device loses it, with the
    # safety hull enforcing the frost floor at the command boundary.
    heating = {
        entity_id: TrvDesired(
            entity_id=entity_id,
            hvac_mode=state.mode.hvac_mode,
            setpoint=snapshot.heat_target_temperature,
        )
        for entity_id in addressed
    }
    return DesiredState(call_for_heat=True, trvs=heating)


def decide(
    snapshot: WorldSnapshot, state: KernelState
) -> tuple[DesiredState, KernelState]:
    """Map one world snapshot onto the desired state of every TRV.

    The deterministic precedence cascade (top wins): released devices
    (the whole room, or every TRV on its own),
    the lifecycle and maintenance gate, mode OFF, an open window while
    window detection is on, no call for heat, and otherwise heating to
    the target.

    The input state is never mutated; a fresh successor state is returned.
    The flight recorder records the input as the pre-decide state of the
    cycle.

    Parameters
    ----------
    snapshot : WorldSnapshot
        Immutable observation of the world for this control cycle.
    state : KernelState
        Controller-side state threaded through the kernel.

    Returns
    -------
    tuple[DesiredState, KernelState]
        The desired state to apply to the devices and the updated kernel
        state.
    """
    # Advance the kernel-owned regions from this observation: lifecycle
    # promotes STARTING to RUNNING once the grace window has passed, and
    # the per-TRV reachability regions track availability.
    state = replace(
        state,
        lifecycle=lifecycle_tick(state.lifecycle, snapshot.now),
        reachability={
            entity_id: reachability_step(
                state.reachability.get(entity_id, ReachabilityState()),
                trv.available,
                snapshot.now_monotonic,
            )
            for entity_id, trv in snapshot.trvs.items()
        },
    )

    addressed = _addressed(snapshot)
    pre_block = _pre_anomaly_block(snapshot, state)
    anomaly = (
        anomaly_step(
            state.anomaly,
            snapshot,
            control_mode=state.control_mode.mode,
            heating_blocked_by=pre_block,
            contact_open=state.window.effective_open or state.door.effective_open,
            addressed_trvs=addressed,
        )
        if state.anomaly_detection
        else AnomalyState()
    )
    night_setback = (
        night_setback_step(
            state.night_setback,
            now=snapshot.now,
            supply_missing=anomaly.no_heat_delivery.is_visible,
        )
        if state.anomaly_detection
        else NightSetbackState()
    )
    state = replace(state, anomaly=anomaly, night_setback=night_setback)
    desired = _cascade_desired(snapshot, state, addressed)
    state = replace(
        state,
        quiet_valve=quiet_valve_step(
            state.quiet_valve,
            sleep_heats=(
                snapshot.preset_mode == Preset.SLEEP
                and desired.heating_blocked_by is None
                and state.control_mode.mode == ControlMode.OPTIMAL
            ),
            tolerance_kelvin=snapshot.sleep_valve_tolerance_kelvin,
            room_temperature=snapshot.room_temperature,
            target_temperature=snapshot.heat_target_temperature,
            now=snapshot.now,
            now_monotonic=snapshot.now_monotonic,
        ),
    )
    anomalies, trv_anomalies = anomaly_visible_codes(anomaly)
    if anomalies or trv_anomalies:
        desired = replace(desired, anomalies=anomalies, trv_anomalies=trv_anomalies)
    return desired, state
