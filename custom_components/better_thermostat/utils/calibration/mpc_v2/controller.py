"""MPC v2 controller stack and its persistence snapshot."""

from __future__ import annotations

from collections import deque
from collections.abc import Mapping
from dataclasses import asdict, dataclass, field, replace
import logging
import math

import numpy as np

from ...stored_values import stored_float
from ..mpc_v2_internals._types import FloatArray
from ..mpc_v2_internals.dob import DisturbanceObserver
from ..mpc_v2_internals.governor import ScalarReferenceGovernor
from ..mpc_v2_internals.kalman import KalmanObserver
from ..mpc_v2_internals.plant import PlantModelRC2
from ..mpc_v2_internals.qp_optimiser import QpOptimiser
from ..mpc_v2_internals.report_band import ReportBand
from ..mpc_v2_internals.rest_lessons import RestLessons, RestState
from ..mpc_v2_internals.smith import SmithPredictor
from .io import MpcV2Diagnostics
from .params import MpcV2Params

_LOGGER = logging.getLogger(__name__)

# Snapshot format version. Bump when adding/renaming persisted fields so
# restore_snapshot can refuse payloads from a future Better Thermostat
# release. Pre-versioning snapshots are treated as version 0.
SNAPSHOT_VERSION = 4

# Snapshots up to this version mark an absent cycle stamp with a number
# instead of a null: ``last_t_s`` with ``0.0``, ``next_mpc_t_s`` and
# ``last_mpc_t_s`` with ``-1.0``. The stamps are wall-clock epoch seconds, so
# no real cycle carries either value.
_LAST_SENTINEL_STAMP_VERSION = 2

# Predicted gains may not talk the plan into more than this much steady-state
# setback below the setpoint: with a positive disturbance D and the room's
# time constant tau, the holding input falls by D * tau. Capping D at
# ``margin / tau`` keeps the forecast from turning an unknown disturbance into
# a cold room.
PREDICTIVE_SETBACK_MARGIN_K = 1.5

# Steps arriving closer together than this carry no new information: in a
# multi-TRV group every TRV dispatch steps the same shared controller within
# one control pass, milliseconds apart. Re-folding the same room measurement
# would shrink the Kalman covariance without evidence, so those repeat steps
# return the last command unchanged.
MIN_STEP_DT_S = 1.0


# How long a valve that rests is taken to stay on its opening, and the steps
# the model is read at. A shorter horizon opens further and overshoots later,
# a longer one heats a cold room up more slowly.
REST_HORIZON_S = 3 * 3600.0
REST_STEP_S = 900.0


# Store key of ``ControllerSnapshot.rest_correction_K_per_min``, for a reader
# that has no controller at hand.
STORED_REST_CORRECTION = "rest_correction_K_per_min"

# Store key of ``ControllerSnapshot.rg_v``. The stores on disk carry the
# governor state under this name, so it is the key read and written.
_STORED_RG_V = "rg_v_C"


def _stored_version(value: object) -> int:
    """Return a stored snapshot version, with ``int()`` semantics on JSON scalars.

    Raises ``TypeError`` for a null, a list or an object, which drops the
    snapshot like any other value that is not a number.
    """
    if isinstance(value, int | float | str):
        return int(value)
    raise TypeError(f"snapshot version is not a number: {value!r}")


def _stored_floats(value: object, name: str) -> list[float]:
    """Return a stored list of numbers as floats.

    Anything other than a list raises ``TypeError``, and so does an element
    that is not a number, so the caller drops the snapshot.
    """
    if not isinstance(value, (list, tuple)):
        raise TypeError(f"{name} is not a list")
    return [stored_float(x) for x in value]


def _optional_float(value: object) -> float | None:
    """Return a stored nullable number, ``None`` for a stored null."""
    return None if value is None else stored_float(value)


def _stored_stamp(value: object, version: int, *, zero_is_absent: bool) -> float | None:
    """Return a stored cycle stamp, ``None`` when the snapshot marks it absent.

    An absent stamp is a missing key or a null. A snapshot up to
    ``_LAST_SENTINEL_STAMP_VERSION`` marks it with a number the controller
    read as absent instead: a negative one, and also ``0.0`` when
    ``zero_is_absent`` is set.
    """
    stamp = _optional_float(value)
    if stamp is None or version > _LAST_SENTINEL_STAMP_VERSION:
        return stamp
    if stamp < 0.0 or (zero_is_absent and stamp == 0.0):
        return None
    return stamp


@dataclass
class ControllerSnapshot:
    """Typed, JSON-round-trippable snapshot of the full controller state.

    Field names are the persisted JSON keys, except ``rg_v``, which is stored
    as ``rg_v_C``. :meth:`to_mapping` produces the stored mapping and
    :meth:`from_mapping` rebuilds it defensively on load. Arrays are plain lists
    so the HA Store round-trips them unchanged.
    """

    v: int
    x_hat: list[float]
    kalman_P: list[list[float]]
    D_hat_K_per_min: float
    last_u: float
    e_integral_K_min: float
    u_history: list[float]
    rg_v: float | None
    # Wall-clock seconds of the last observer cycle, the next due plan and
    # the last plan; ``None`` while there is none.
    last_t_s: float | None
    next_mpc_t_s: float | None
    last_mpc_t_s: float | None = None
    # ``None`` for a snapshot written before the planning reading existed;
    # the restore then starts it from zero.
    planning_disturbance: float | None = None
    # The command the last plan settled on. ``None`` for a snapshot written
    # before it was stored; the restore then takes ``last_u`` for it.
    last_command_u: float | None = None
    # The last room reading and the recent steps between distinct readings,
    # from which the sensor's reporting threshold is estimated.
    last_room_reading: float | None = None
    room_report_steps: list[float] = field(default_factory=list)
    # When each command of ``u_history`` was sent, in wall-clock seconds.
    # Empty for a snapshot written before they were stored.
    u_times: list[float] = field(default_factory=list)
    # What the nights taught about the opening to rest on. Zero for a snapshot
    # written before anything was learned from them.
    rest_correction_K_per_min: float = 0.0
    # When the valve came to rest for the night and when it was last seen
    # resting, in wall-clock seconds.
    rest_night_began_s: float | None = None
    rest_rested_s: float | None = None

    def to_mapping(self) -> dict[str, object]:
        """Return the mapping the HA Store persists."""
        data = asdict(self)
        data[_STORED_RG_V] = data.pop("rg_v")
        return data

    @classmethod
    def from_mapping(cls, raw: Mapping[str, object]) -> ControllerSnapshot | None:
        """Parse a persisted mapping; ``None`` for a future version or bad data.

        This is the single place raw (untyped) persisted data is validated and
        coerced; missing keys fall back to the controller's construction
        defaults, so a partial snapshot degrades gracefully. A snapshot with
        non-numeric or non-finite values is dropped entirely — ``float`` accepts
        ``NaN`` and infinity, and either one spreads through the observer into
        every later command, so the controller boots fresh instead of running on
        poisoned state. A stored ``null`` in ``rg_v_C`` means "no governor
        state", a missing or ``null`` ``planning_disturbance`` means "start it
        from zero", and a missing or ``null`` ``last_command_u`` means "the
        last input is the command". A missing or ``null``
        ``last_room_reading`` means "no reading yet". A missing or ``null`` cycle stamp
        (``last_t_s``, ``next_mpc_t_s``, ``last_mpc_t_s``) means "no such cycle
        yet"; a snapshot of version 2 or older marks that with ``0.0`` in
        ``last_t_s`` and a negative number in the other two, which load as
        ``None``. ``x_hat``,
        ``u_history``, ``room_report_steps``, ``u_times``, ``kalman_P`` and each row of
        ``kalman_P`` have to be lists; a value of any other shape drops the
        snapshot as non-numeric. A 2×2 ``kalman_P``, as version 3 and older
        store it, holds no disturbance; the restore keeps its default variance.
        """
        try:
            version = _stored_version(raw.get("v", 0))
            if version > SNAPSHOT_VERSION:
                _LOGGER.warning(
                    "MPC v2 snapshot version %d > supported %d; ignoring",
                    version,
                    SNAPSHOT_VERSION,
                )
                return None
            kalman_rows = raw.get("kalman_P", [])
            if not isinstance(kalman_rows, (list, tuple)):
                raise TypeError("kalman_P is not a list")
            snapshot = cls(
                v=version,
                x_hat=_stored_floats(raw.get("x_hat", []), "x_hat"),
                kalman_P=[_stored_floats(row, "kalman_P row") for row in kalman_rows],
                D_hat_K_per_min=stored_float(raw.get("D_hat_K_per_min", 0.0)),
                last_u=stored_float(raw.get("last_u", 0.0)),
                e_integral_K_min=stored_float(raw.get("e_integral_K_min", 0.0)),
                u_history=_stored_floats(raw.get("u_history", []), "u_history"),
                rg_v=_optional_float(raw.get(_STORED_RG_V)),
                last_t_s=_stored_stamp(
                    raw.get("last_t_s"), version, zero_is_absent=True
                ),
                next_mpc_t_s=_stored_stamp(
                    raw.get("next_mpc_t_s"), version, zero_is_absent=False
                ),
                last_mpc_t_s=_stored_stamp(
                    raw.get("last_mpc_t_s"), version, zero_is_absent=False
                ),
                planning_disturbance=_optional_float(raw.get("planning_disturbance")),
                last_command_u=_optional_float(raw.get("last_command_u")),
                last_room_reading=_optional_float(raw.get("last_room_reading")),
                room_report_steps=_stored_floats(
                    raw.get("room_report_steps", []), "room_report_steps"
                ),
                u_times=_stored_floats(raw.get("u_times", []), "u_times"),
                rest_correction_K_per_min=stored_float(
                    raw.get(STORED_REST_CORRECTION, 0.0)
                ),
                rest_night_began_s=_optional_float(raw.get("rest_night_began_s")),
                rest_rested_s=_optional_float(raw.get("rest_rested_s")),
            )
        except TypeError, ValueError, OverflowError:
            _LOGGER.warning("MPC v2 snapshot contains non-numeric data; ignoring")
            return None
        numbers = [
            *snapshot.x_hat,
            *(x for row in snapshot.kalman_P for x in row),
            *snapshot.u_history,
            *snapshot.room_report_steps,
            *snapshot.u_times,
            snapshot.D_hat_K_per_min,
            snapshot.last_u,
            snapshot.e_integral_K_min,
            snapshot.rest_correction_K_per_min,
            *(
                x
                for x in (
                    snapshot.last_t_s,
                    snapshot.next_mpc_t_s,
                    snapshot.last_mpc_t_s,
                    snapshot.rg_v,
                    snapshot.planning_disturbance,
                    snapshot.last_room_reading,
                    snapshot.rest_night_began_s,
                    snapshot.rest_rested_s,
                )
                if x is not None
            ),
            *([] if snapshot.last_command_u is None else [snapshot.last_command_u]),
        ]
        if not all(math.isfinite(x) for x in numbers):
            _LOGGER.warning("MPC v2 snapshot contains non-finite data; ignoring")
            return None
        return snapshot


class MpcV2Controller:
    """Glue: plant + Kalman + Smith + DOB + governor + QP.

    Lifetime is one room. The plant params are a fixed prior for the
    controller's lifetime, except the flow temperature, which
    :meth:`set_flow_temperature` moves; rehydration from persistent state goes through
    :meth:`export_snapshot` / :meth:`restore_snapshot`.
    """

    def __init__(self, mpc_params: MpcV2Params) -> None:
        """Build the controller stack (plant, observers, optimiser, governor).

        Parameters
        ----------
        mpc_params : MpcV2Params
            Plant prior plus observer/optimiser/governor tunables. The ``qp``
            sub-params are copied because ``step_s`` is rewritten below, so the
            caller's object is never mutated.
        """
        # Copy the one sub-param this controller mutates in place — ``qp``
        # (``step_s`` rewritten below) — so the caller's object is never
        # aliased. It is a flat dataclass, so a shallow ``replace`` fully
        # isolates it; the read-only plant/kalman/dob/governor params are
        # shared by reference.
        mpc_params = replace(mpc_params, qp=replace(mpc_params.qp))
        self.params = mpc_params
        # Plant-aware MPC step: faster envelopes ⇒ finer grid. One-shot at
        # construction so the QP workspace is built once.
        if mpc_params.qp.adaptive_step_s:
            tau_eff = max(mpc_params.plant.tau_room_min, 1.0)
            target = tau_eff * mpc_params.qp.adaptive_step_s_per_tau
            mpc_params.qp.step_s = max(
                mpc_params.qp.adaptive_step_s_min,
                min(mpc_params.qp.adaptive_step_s_max, target),
            )
        self.plant_fine = PlantModelRC2(mpc_params.plant, dt_s=mpc_params.plant_step_s)
        self.plant_coarse = PlantModelRC2(mpc_params.plant, dt_s=mpc_params.qp.step_s)
        self.dob = DisturbanceObserver(
            mpc_params.dob, tau_room_min=mpc_params.plant.tau_room_min
        )
        self.kalman = KalmanObserver(
            self.plant_fine,
            mpc_params.kalman,
            disturbance_bound_K_per_min=self.dob.bound_K_per_min,
        )
        self.report_band = ReportBand()
        self.rest_lessons = RestLessons(
            self.plant_fine, mpc_params.dob.max_reading_interval_s
        )
        self.smith = SmithPredictor(self.plant_fine)
        self.optimiser = QpOptimiser(self.plant_coarse, mpc_params.qp)
        self.governor = ScalarReferenceGovernor(self.plant_coarse, mpc_params.governor)

        self._u_history: deque[float] = deque(maxlen=64)
        # When each entry of ``_u_history`` was commanded, oldest first.
        self._u_times: deque[float] = deque(maxlen=64)
        # ``_last_u`` is the best known plant input of the previous cycle: the
        # applied valve fraction once the caller confirms one, the command
        # until then. The observer, the integral and the rate limit read it.
        # ``_command_u`` is what the last plan settled on; between re-plans the
        # controller keeps commanding it, whatever the device reported since.
        self._last_u: float = 0.0
        self._command_u: float = 0.0
        self._last_t_s: float | None = None
        self._next_mpc_t_s: float | None = None
        self._last_mpc_t_s: float | None = None
        self._initialised: bool = False
        # The last opening chosen to rest on.
        self._chosen_rest_u: float = 0.0
        self._planned = False
        self._paused: bool = False

    @property
    def initialised(self) -> bool:
        """Return whether the observer holds an estimate of the room."""
        return self._initialised

    def step(
        self,
        t_s: float,
        T_room: float,
        T_target: float,
        T_outdoor: float,
        T_rad: float | None = None,
        u_max: float = 1.0,
        learning_paused: bool = False,
        room_airs: bool = False,
        plans_to_rest: bool = False,
        command_rests: bool = False,
        room_reading_from_trvs: bool = False,
        predicted_disturbance_K_per_min: tuple[float, ...] = (),
    ) -> tuple[float, MpcV2Diagnostics]:
        """Run one control cycle. Returns (valve_fraction, diagnostics).

        Parameters
        ----------
        t_s : float
            Wall-clock timestamp of this cycle in seconds; drives the dt used
            by the disturbance observer and the MPC re-plan cadence.
        T_room : float
            Measured room temperature — the sole Kalman measurement. The
            same value as on the previous cycle counts as no new report: the
            room is then known to lie only within the sensor's reporting
            threshold of it.
        T_target : float
            Setpoint handed to the reference governor and QP.
        T_outdoor : float
            Outdoor temperature for the loss term and feed-forward.
        T_rad : float | None, optional
            Measured radiator temperature. Used only to seed the initial
            Kalman estimate on the very first cycle (falling back to
            ``T_room`` when ``None``); ignored on every subsequent cycle.
        u_max : float, optional
            Highest valve fraction the caller will pass on this cycle, such as
            the user's maximum opening. The plan stays below it and the
            integral's anti-windup treats it as the upper rail.
        learning_paused : bool, optional
            Hold the disturbance estimate, the reporting-threshold estimate
            and the error integral. The room
            does not answer the valve while learning is paused, so what the
            observer corrects then is no load the room will carry after the
            pause. The observer keeps tracking the room and the plan runs on
            the held values; the integral counts at most one re-plan step
            after the pause, so nothing is caught up.
        room_airs : bool, optional
            A window or a door is open or the room recovers from it. What the
            room does then teaches nothing about the opening the valve rests
            on.
        plans_to_rest : bool, optional
            Answer with the one opening that keeps the room closest to the
            setpoint when the valve stays on it for ``REST_HORIZON_S``,
            whether or not a plan is due. The first move of a plan is no such
            answer: the plan limits how far it goes and counts on the moves
            after it.
        command_rests : bool, optional
            Keep the command of the last plan although a new plan is due: the
            valve is to stay where it is. The observer goes on learning from
            the room under that command, and the plan that is due is made on
            the first cycle the command no longer rests.
        room_reading_from_trvs : bool, optional
            ``T_room`` is the TRVs' substitute for a failed room sensor. It
            counts as a fresh reading and teaches the reporting threshold
            nothing.
        predicted_disturbance_K_per_min : tuple[float, ...], optional
            Learned gain expected at each future QP step. Clamped to a
            positive hazard below :data:`PREDICTIVE_SETBACK_MARGIN_K`; the
            plan then sees the disturbance estimate plus the change of that
            gain from its first step on. Empty or unusable entries leave the
            constant disturbance estimate in charge.

        Between re-plans the cycle returns the command of the last plan. The
        applied input the caller confirms through :meth:`set_applied_u` feeds
        the observer and the next plan, but does not become the command: a
        device that reports its position late would otherwise turn its old
        position into a new command.
        """
        self._planned = False
        if not self._initialised:
            T_rad_init = T_rad if T_rad is not None else T_room
            self.kalman.initialise(np.array([T_room, T_rad_init]))
            self.kalman.restore_disturbance(self.dob.D_hat_K_per_min)
            self._next_mpc_t_s = t_s
            self._initialised = True

        self._forget_stamps_ahead_of_the_clock(t_s)
        if self._last_t_s is None:
            dt_s = self.params.plant_step_s
        else:
            dt_s = t_s - self._last_t_s
            if dt_s < MIN_STEP_DT_S:
                # Stamps a second or more ahead of the clock are gone by now,
                # so this sees only a repeat less than 1 s before or after the
                # last cycle. It reuses the previous state and must NOT advance
                # _last_t_s, otherwise a stale timestamp would reach the
                # disturbance estimate.
                return self._command_u, self._diagnostics()
        self._last_t_s = t_s

        # The observer follows real elapsed time.  The QP below intentionally
        # remains on its fixed coarse planning grid; mixing those two time
        # bases was the source of large artificial DOB excursions on sparse
        # (typically five-minute) Home Assistant updates.
        # An interval beyond ``max_reading_interval_s`` spans a pause of the
        # controller; what the room did then is no load it carries now.
        learn = (
            not learning_paused
            and not self._paused
            and dt_s <= self.params.dob.max_reading_interval_s
        )
        self.kalman.disturbance_bound_K_per_min = self.dob.track_settling(
            t_s, T_room, T_target, paused=not learn
        )
        self._paused = False
        band_K = self._report_band_for(T_room, learn, room_reading_from_trvs)
        dead_time_s = self.params.plant.valve_command_delay_s
        x_hat = self.kalman.update(
            T_room,
            (
                self._last_u
                if dead_time_s <= 0.0
                else self._mean_input_at_radiator(t_s - dt_s, t_s, dead_time_s)
            ),
            T_outdoor,
            dt_s=dt_s,
            band_K=band_K,
            report_threshold_K=self.report_band.threshold_K,
            learn_disturbance=learn,
        )
        if not learning_paused:
            # An interval that learns nothing leaves the planning reading
            # where it stood, as one that spans a pause of the controller.
            self.dob.follow(self.kalman.disturbance_K_per_min, dt_s if learn else 0.0)

        # The governor runs behind the observer and judges which setpoints are
        # reachable on this cycle's fast estimate. The QP plans with the slow
        # ``planning_rate`` instead, which lags too far for that judgement: a
        # setpoint out of reach would keep the valve off its rail.
        sp_for_opt = self.governor.update(
            T_sp=T_target,
            T_outdoor=T_outdoor,
            T_room_now=T_room,
            D_hat_K_per_min=self.dob.D_hat_K_per_min,
        )

        self._follow_rest(
            t_s,
            float(x_hat[0]) - T_target,
            u_max,
            command_rests=command_rests and not room_airs,
            is_set=plans_to_rest and not room_airs,
            faulty=learning_paused or room_reading_from_trvs,
        )

        if command_rests:
            return self._command_u, self._diagnostics()
        if plans_to_rest:
            opening = self._opening_to_rest_on(
                x_hat,
                sp_for_opt,
                T_outdoor,
                u_max,
                self.dob.planning_rate + self.rest_lessons.correction_at(t_s),
            )
            self._chosen_rest_u = opening
            return self._settle_on(opening, t_s), self._diagnostics()
        if self._next_mpc_t_s is not None and t_s < self._next_mpc_t_s:
            return self._command_u, self._diagnostics()

        # The window is the dead time rounded up to whole QP steps. Beyond the
        # dead time it replays commands the radiator already received, which
        # leads the plan by up to one step. Against the exact window the lead
        # costs nothing on the benchmark and gains where the real dead time
        # exceeds the assumed one.
        window_s = (
            math.ceil(dead_time_s / self.plant_coarse.dt_s) * self.plant_coarse.dt_s
            if dead_time_s > 0.0
            else 0.0
        )
        x_pred = self.smith.predict(
            x_hat,
            self._commands_between(t_s - window_s, t_s),
            T_outdoor,
            self.dob.planning_rate,
        )

        # Hand over the time since the previous plan; the optimiser counts at
        # most one re-plan step of it. The first plan has no preceding
        # control interval.
        if self._last_mpc_t_s is not None and not learning_paused:
            self.optimiser.update_integral(
                T_room=T_room,
                T_sp=sp_for_opt,
                u_applied=self._last_u,
                dt_s=max(0.0, t_s - self._last_mpc_t_s),
                u_max=u_max,
            )

        predicted_profile = self._planned_disturbance(
            predicted_disturbance_K_per_min, self.dob.planning_rate
        )
        u = self.optimiser.solve(
            x_pred=x_pred,
            T_sp=sp_for_opt,
            T_outdoor=T_outdoor,
            u_last=self._last_u,
            D_hat_K_per_min=self.dob.planning_rate,
            u_max=u_max,
            move_suppression_factor=self.report_band.move_suppression_factor,
            D_profile_K_per_min=predicted_profile,
        )
        return self._settle_on(u, t_s), self._diagnostics()

    def _settle_on(self, u: float, t_s: float) -> float:
        """Record ``u`` as the command the plan at ``t_s`` settled on."""
        if not self._u_times:
            # The valve held the previous input until this first command.
            self._u_history.append(self._last_u)
            self._u_times.append(t_s)
        self._last_u = u
        self._command_u = u
        self._u_history.append(u)
        self._u_times.append(t_s)
        self._last_mpc_t_s = t_s
        self._next_mpc_t_s = t_s + self.params.qp.step_s
        self._planned = True
        return u

    def _follow_rest(
        self,
        t_s: float,
        miss_K: float,
        u_max: float,
        *,
        command_rests: bool,
        is_set: bool,
        faulty: bool,
    ) -> None:
        """Let the rest lessons follow this cycle.

        Parameters
        ----------
        t_s : float
            The time of the cycle in seconds.
        miss_K : float
            How far the room is above its target.
        u_max : float
            The highest valve fraction the caller passes on.
        command_rests : bool
            The valve rests on the command it has, and the room answers it.
        is_set : bool
            The valve is to rest on the command of this cycle.
        faulty : bool
            A fault moves the room or its reading, and may have for a while.
        """
        if faulty:
            self.rest_lessons.discard(t_s)
        elif command_rests:
            self.rest_lessons.observe(
                t_s,
                miss_K,
                self._command_u,
                self._chosen_rest_u,
                self._widest_opening(u_max),
            )
        elif is_set:
            self.rest_lessons.valve_is_set(t_s)
        else:
            self.rest_lessons.end()

    def _opening_to_rest_on(
        self,
        x_hat: FloatArray,
        T_sp: float,
        T_outdoor: float,
        u_max: float,
        disturbance_rate: float,
    ) -> float:
        """Return the constant opening that keeps the room closest to ``T_sp``.

        The plant model runs each whole percent over ``REST_HORIZON_S``; the
        least squared distance wins, and of two alike the smaller opening.
        """

        def distance(percent: int) -> float:
            course = self.plant_fine.room_course(
                x_hat,
                percent / 100.0,
                T_outdoor,
                step_s=REST_STEP_S,
                steps=int(REST_HORIZON_S / REST_STEP_S),
                disturbance_rate=disturbance_rate,
            )
            return sum((room - T_sp) ** 2 for room in course)

        widest = round(self._widest_opening(u_max) * 100.0)
        return min(range(widest + 1), key=distance) / 100.0

    def _widest_opening(self, u_max: float) -> float:
        """Return the widest whole-percent opening within ``u_max``."""
        return int(round(self.optimiser.upper_bound(u_max) * 100.0, 6)) / 100.0

    def _bounded_disturbance(
        self, profile: tuple[float, ...]
    ) -> tuple[float | None, ...] | None:
        """Clamp a predicted-gain profile to the anti-setback safety hull.

        An entry that is not a finite number is ``None``: the forecast says
        nothing for that step. ``None`` for the whole profile when it holds
        no gain at all.
        """
        if not profile:
            return None
        cap = PREDICTIVE_SETBACK_MARGIN_K / max(
            1.0, self.plant_fine.params.tau_room_min
        )
        bounded: list[float | None] = []
        for value in profile:
            if not isinstance(value, int | float) or not math.isfinite(value):
                bounded.append(None)
                continue
            bounded.append(max(0.0, min(cap, float(value))))
        return tuple(bounded) if any(bounded) else None

    def _planned_disturbance(
        self, gains: tuple[float, ...], measured_K_per_min: float
    ) -> tuple[float, ...] | None:
        """Return the disturbance of each plan step, anchored on the measured one.

        The observer's estimate holds whatever gain the room has right now and
        every loss, which the profile knows nothing of. The plan therefore
        keeps the estimate and adds how the predicted gain changes from the
        first step the forecast speaks for. A predicted gain that ends takes
        away no more than the gain the observer measures: one the room does
        not have today cannot end. A step the forecast says nothing for keeps
        the estimate. ``None`` leaves the constant estimate in charge.
        """
        bounded = self._bounded_disturbance(gains)
        if bounded is None or not math.isfinite(measured_K_per_min):
            return None
        reference = next(gain for gain in bounded if gain is not None)
        floor = -max(0.0, measured_K_per_min)
        return tuple(
            measured_K_per_min
            if gain is None
            else measured_K_per_min + max(floor, gain - reference)
            for gain in bounded
        )

    @property
    def planned(self) -> bool:
        """Return whether the last cycle made a new plan, not repeated a command."""
        return self._planned

    @property
    def paused(self) -> bool:
        """Return whether the next cycle follows a skipped one."""
        return self._paused

    def mark_paused(self, t_s: float | None = None) -> None:
        """Note that the controller skipped a cycle (window open, heating off).

        The next cycle's interval then spans the pause, in which the room
        followed an input the controller did not command; the observer tracks
        the room across it but learns no disturbance from it.

        The valve is closed while the controller is paused. The first skipped
        cycle at ``t_s`` records that closed valve as the command in force
        from then on, so the observer, which reads the input at the radiator
        from the commands sent, sees the radiator cool down across the pause,
        and the first plan after it starts from a closed valve. A valve that
        refused to close is accounted for by :meth:`drop_refused_closure` when
        the pause ends.

        The closed valve ends a rest as well: an opening that returns after
        the pause has not held the room through it.
        """
        self.rest_lessons.end()
        if t_s is not None and not self._paused:
            self._last_u = 0.0
            if self._u_times and t_s > self._u_times[-1] and self._u_history[-1] != 0.0:
                self._u_history.append(0.0)
                self._u_times.append(t_s)
        self._paused = True

    def _report_band_for(
        self, T_room: float, learn: bool, from_trvs: bool
    ) -> float | None:
        """Return the band half-width for a repeated reading, ``None`` for a fresh one.

        While ``learn`` is off the threshold estimate holds: a reading after a
        pause can differ from the last by any amount. A reading the TRVs
        substitute for the room sensor is always fresh, and the room sensor's
        first reading after it adds no step.
        """
        if from_trvs:
            self.report_band.forget_reading()
            return None
        if learn:
            return self.report_band.observe(T_room)
        repeated = T_room == self.report_band.last_reading
        self.report_band.last_reading = T_room
        return self.report_band.threshold_K if repeated else None

    def _forget_stamps_ahead_of_the_clock(self, t_s: float) -> None:
        """Drop the stored stamps when the last cycle lies ahead of the clock.

        A stamp less than ``MIN_STEP_DT_S`` ahead counts as a repeat of the
        last cycle and stays.

        The stamps are read from the wall clock, which can step back (a time
        sync, a host with a wrong clock at boot). A stamp from before the step
        lies in the future of every cycle after it, so the interval since it
        comes out negative and the cycle would repeat the last command until
        the clock catches up. The stamps then count as absent and the next
        cycle runs as a first cycle does: the observer advances by one plant
        step, the plan is due now and starts without a preceding control
        interval. The stamp of the last plan needs no reset: the interval
        measured from it is floored at zero and the plan replaces it. The
        estimates and the error integral are kept. The command history
        shrinks to the command the valve holds, stamped now, so no command
        counts twice when the commands in flight are replayed.
        """
        if self._last_t_s is not None and self._last_t_s - t_s >= MIN_STEP_DT_S:
            self._last_t_s = None
            self._next_mpc_t_s = None
            self._u_history.clear()
            self._u_times.clear()
            self._u_history.append(self._last_u)
            self._u_times.append(t_s)

    def export_snapshot(self) -> ControllerSnapshot:
        """Return a typed snapshot of the controller state for persistence."""
        return ControllerSnapshot(
            v=SNAPSHOT_VERSION,
            x_hat=[float(x) for x in self.kalman.x_hat],
            kalman_P=[[float(x) for x in row] for row in self.kalman.P],
            D_hat_K_per_min=self.kalman.disturbance_K_per_min,
            last_u=self._last_u,
            e_integral_K_min=self.optimiser.e_integral_K_min,
            u_history=[float(u) for u in self._u_history],
            rg_v=self.governor.state(),
            last_t_s=self._last_t_s,
            next_mpc_t_s=self._next_mpc_t_s,
            last_mpc_t_s=self._last_mpc_t_s,
            planning_disturbance=self.dob.planning_filtered,
            last_command_u=self._command_u,
            last_room_reading=self.report_band.last_reading,
            room_report_steps=self.report_band.steps,
            u_times=[float(t) for t in self._u_times],
            rest_correction_K_per_min=self.rest_lessons.state.correction_K_per_min,
            rest_night_began_s=self.rest_lessons.state.night_began_s,
            rest_rested_s=self.rest_lessons.state.rested_s,
        )

    def restore_snapshot(self, snap: ControllerSnapshot) -> None:
        """Seed controller state from a snapshot, mutating sub-state in place.

        An estimate or covariance that is empty, wrong-shaped or non-finite (a
        partial or corrupted snapshot) leaves the freshly constructed defaults
        in place — a mis-shaped or ``NaN`` covariance would otherwise poison
        every subsequent Kalman update. The covariance additionally has to be
        symmetric and positive semi-definite, which
        :meth:`KalmanObserver.restore_covariance` decides. Version gating lives
        in :meth:`ControllerSnapshot.from_mapping`.
        """
        n = self.plant_fine.state_dim
        x_hat = np.asarray(snap.x_hat, dtype=float)
        seeded = x_hat.shape == (n,) and bool(np.all(np.isfinite(x_hat)))
        if seeded:
            self.kalman.initialise(x_hat)
        if snap.kalman_P and not self.kalman.restore_covariance(snap.kalman_P):
            _LOGGER.warning(
                "MPC v2 snapshot covariance is unusable; the observer keeps "
                "its default uncertainty and re-learns"
            )
        self.dob.restore(snap.D_hat_K_per_min, snap.planning_disturbance)
        self.kalman.disturbance_bound_K_per_min = self.dob.bound_K_per_min
        self.kalman.restore_disturbance(self.dob.D_hat_K_per_min)
        self.report_band.restore(snap.last_room_reading, snap.room_report_steps)
        self.optimiser.e_integral_K_min = snap.e_integral_K_min
        self._last_u = snap.last_u
        self._command_u = (
            snap.last_u if snap.last_command_u is None else snap.last_command_u
        )
        for u in snap.u_history:
            self._u_history.append(u)
        if len(snap.u_times) == len(self._u_history):
            self._u_times.extend(snap.u_times)
        elif snap.last_mpc_t_s is not None:
            # A snapshot without command times: the plans ran about one QP
            # step apart, the newest at the last plan.
            newest = len(self._u_history) - 1
            for k in range(len(self._u_history)):
                self._u_times.append(
                    snap.last_mpc_t_s - (newest - k) * self.params.qp.step_s
                )
        self.governor.restore(snap.rg_v)
        self.rest_lessons.restore(
            RestState(
                snap.rest_correction_K_per_min,
                snap.rest_night_began_s,
                snap.rest_rested_s,
            )
        )
        self._last_t_s = snap.last_t_s
        self._next_mpc_t_s = snap.next_mpc_t_s
        self._last_mpc_t_s = snap.last_mpc_t_s
        # The controller counts as initialised only when the snapshot carried a
        # usable estimate. Without one the Kalman filter still holds its
        # construction default, so the first :meth:`step` has to seed it from
        # the measurement instead of treating the default as restored state.
        self._initialised = seeded

    def set_flow_temperature(self, flow_temperature: float) -> None:
        """Model the room with water of ``flow_temperature`` (°C) from now on.

        The observer, the predictor, the governor and the optimiser read it
        off the two plant models. The estimates describe the room and stay.
        """
        if flow_temperature == self.params.plant.T_water:
            return
        plant = replace(self.params.plant, T_water=flow_temperature)
        self.params.plant = plant
        self.plant_fine.params = plant
        self.plant_coarse.params = plant

    def set_applied_u(self, u: float) -> None:
        """Record the valve fraction actually applied to the TRV.

        When the caller clamps the command (e.g. ``max_opening_percent``), the
        Kalman observer, Smith predictor and rate limiter must see the applied
        value on the next cycle rather than the optimiser's uncapped request,
        otherwise their state drifts from the real plant input. The command
        returned between re-plans stays the planned one. The history of sent
        commands, which the Smith predictor replays and the observer delays
        by the dead time, keeps what was sent: a position report that lags
        the valve would otherwise overwrite a command still in flight.

        Parameters
        ----------
        u : float
            Applied valve fraction in ``[0, 1]``.
        """
        self._last_u = max(0.0, min(1.0, u))

    def drop_refused_closure(self) -> None:
        """Forget the closed valve a pause recorded, which the valve refused.

        The command before the pause then stayed in force across it. Only an
        entry later than the last cycle is a pause's; every other one is a
        command of a cycle and stays.
        """
        if (
            self._u_times
            and self._last_t_s is not None
            and self._u_times[-1] > self._last_t_s
        ):
            self._u_history.pop()
            self._u_times.pop()

    def set_command_u(self, u: float) -> None:
        """Record this cycle's bounded command pending device confirmation.

        The command is also the plant input until :meth:`set_applied_u`
        confirms one.
        """
        self._command_u = max(0.0, min(1.0, u))
        self._last_u = self._command_u
        self._record_input(self._last_u)

    def _record_input(self, u: float) -> None:
        """Record ``u`` as the command sent from the last cycle on.

        A command that changes after the newest one was sent starts a new
        entry at the last cycle; one on the cycle of that command replaces it.
        """
        if not self._u_times:
            return
        if (
            self._last_t_s is not None
            and self._last_t_s > self._u_times[-1]
            and u != self._u_history[-1]
        ):
            self._u_history.append(u)
            self._u_times.append(self._last_t_s)
        else:
            self._u_history[-1] = u

    def _commands_between(
        self, start_s: float, end_s: float
    ) -> list[tuple[float, float]]:
        """Return the commands in force over ``[start_s, end_s)``, oldest first.

        Each entry is ``(duration_s, u)``. Before the oldest command with a
        time, the valve held that command, or ``_last_u`` without one.
        """
        if end_s <= start_s:
            return []
        times = list(self._u_times)
        if not times:
            return [(end_s - start_s, self._last_u)]
        values = list(self._u_history)[-len(times) :]
        # Command k is in force from times[k] until the next command; the
        # oldest also covers everything before it.
        bounds = [-math.inf, *times[1:], math.inf]
        segments: list[tuple[float, float]] = []
        for k, u in enumerate(values):
            lo, hi = max(start_s, bounds[k]), min(end_s, bounds[k + 1])
            if hi > lo:
                segments.append((hi - lo, u))
        return segments

    def _mean_input_at_radiator(
        self, start_s: float, end_s: float, dead_time_s: float
    ) -> float:
        """Return the mean valve fraction the radiator received over ``[start_s, end_s)``.

        The radiator receives each command ``dead_time_s`` after it was sent.
        """
        segments = self._commands_between(start_s - dead_time_s, end_s - dead_time_s)
        total = sum(duration for duration, _ in segments)
        if total <= 0.0:
            return self._last_u
        return sum(duration * u for duration, u in segments) / total

    def _diagnostics(self) -> MpcV2Diagnostics:
        disturbance = self.dob.D_hat_K_per_min
        return MpcV2Diagnostics(
            T_room_hat=float(self.kalman.x_hat[0]),
            T_rad_hat=float(self.kalman.x_hat[1]),
            D_hat_K_per_min=disturbance,
            tau_room_min=self.plant_fine.params.tau_room_min,
            coupling_rad_room=self.plant_fine.params.coupling_rad_room,
            normalised_innovation=self.kalman.normalised_innovation,
            disturbance_at_bound=(
                abs(disturbance) > 0.0 and abs(disturbance) >= self.dob.bound_K_per_min
            ),
            unbounded_D_hat_K_per_min=self.kalman.unbounded_disturbance_K_per_min,
        )
