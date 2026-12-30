"""RC2 plant model — continuous-time dynamics + ZOH discretisation.

The state is ``x = [T_room, T_rad]`` and the dynamics are

    τ_room · dT_room/dt = coupling · (T_rad − T_room) − (T_room − T_outdoor)
    τ_rad  · dT_rad/dt  = gain · u · (T_water − T_rad) − (T_rad − T_room)

with ``u ∈ [0,1]`` the valve fraction. The class supplies a one-step Euler
integrator (used by the Smith predictor and the reference-governor sim) and
a linearised (A, B, d) discrete-time system used by Kalman and the QP.
"""

from __future__ import annotations

from dataclasses import dataclass
import math

import numpy as np

from ..plant_preset import DEFAULT_FLOW_TEMPERATURE
from ._types import FloatArray

# The slowest mode of the RC2 dynamics never exceeds
# ``tau_room + (1 + coupling)·tau_rad``. After this many of them any state has
# settled to within e^-20 of its fixed point, so a longer interval is
# propagated over this span only.
SETTLING_TIME_CONSTANTS = 20.0


@dataclass
class PlantParams:
    """Lumped-RC parameters for a single radiator+room thermal mass.

    Defaults model a representative residential envelope (τ_room ≈ 8 h).
    """

    tau_room_min: float = 480.0
    tau_rad_min: float = 15.0
    gain_heater: float = 2.0
    coupling_rad_room: float = 1.0
    T_water: float = DEFAULT_FLOW_TEMPERATURE
    valve_command_delay_s: float = 0.0


class PlantModelRC2:
    """Continuous RC2 plant + zero-order-hold discretisation."""

    def __init__(self, params: PlantParams, dt_s: float) -> None:
        """Bind the lumped-RC parameters and cache the step duration.

        Parameters
        ----------
        params : PlantParams
            Lumped-RC parameters describing the radiator+room thermal mass.
        dt_s : float
            Discretisation step in seconds; also cached in minutes as
            ``dt_min`` for the per-minute thermal time constants.
        """
        self.params = params
        self.dt_s = dt_s
        self.dt_min = dt_s / 60.0

    @property
    def state_dim(self) -> int:
        """Number of state variables (``T_room`` and ``T_rad``)."""
        return 2

    def discrete_step(
        self, x: FloatArray, u: float, T_outdoor: float, D_K_per_min: float = 0.0
    ) -> FloatArray:
        """Forward-Euler one-step propagator."""
        return self._euler_step(x, u, T_outdoor, D_K_per_min, self.dt_min)

    def propagate(
        self,
        x: FloatArray,
        u: float,
        outdoor_temperature: float,
        dt_s: float,
        disturbance_rate: float = 0.0,
    ) -> FloatArray:
        """Advance ``x`` over ``dt_s`` under a constant valve fraction.

        Covers the interval with the sub-steps :meth:`linearised_system`
        composes, each one an Euler step that re-evaluates the valve drive
        ``u·(T_water − T_rad)``, so across a long interval the radiator settles
        below the supply water instead of extrapolating the drive it had at
        the start. Under a constant ``u`` every sub-step is the same affine
        map, so the composition is one matrix power whose cost grows with the
        logarithm of the sub-step count.

        ``disturbance_rate`` (K/min) is a constant heat load on the room. It
        passes through the room's own loss term, so over a long interval it
        shifts the room by at most ``disturbance_rate·τ_room`` rather than
        growing with the interval.
        """
        transition = self._transition(u, outdoor_temperature, dt_s, disturbance_rate)
        n = self.state_dim
        return transition[:n, :n] @ np.asarray(x, dtype=float)[:n] + transition[:n, n]

    def room_course(
        self,
        x: FloatArray,
        u: float,
        outdoor_temperature: float,
        *,
        step_s: float,
        steps: int,
        disturbance_rate: float = 0.0,
    ) -> list[float]:
        """Return the room temperature after each of ``steps`` under one ``u``.

        The same as calling :meth:`propagate` step by step, with the one
        transition all steps share composed once.
        """
        transition = self._transition(u, outdoor_temperature, step_s, disturbance_rate)
        n = self.state_dim
        state = np.append(np.asarray(x, dtype=float)[:n], 1.0)
        course = []
        for _ in range(steps):
            state = transition @ state
            course.append(float(state[0]))
        return course

    def _transition(
        self, u: float, outdoor_temperature: float, dt_s: float, disturbance_rate: float
    ) -> FloatArray:
        """Return the augmented affine matrix that advances a state by ``dt_s``."""
        n_steps, dt_min = self._substeps(dt_s)
        step = self._affine_step(u, outdoor_temperature, dt_min, disturbance_rate)
        return np.linalg.matrix_power(step, n_steps)

    def _euler_step(
        self,
        x: FloatArray,
        u: float,
        outdoor_temperature: float,
        disturbance_rate: float,
        dt_min: float,
    ) -> FloatArray:
        """Advance ``x`` by one Euler step of ``dt_min``; the rate is in K/min."""
        p = self.params
        u_clamped = max(0.0, min(1.0, u))
        T_room, T_rad = float(x[0]), float(x[1])
        dT_rad = (
            p.gain_heater * u_clamped * (p.T_water - T_rad) - (T_rad - T_room)
        ) / p.tau_rad_min
        dT_room = (
            p.coupling_rad_room * (T_rad - T_room) - (T_room - outdoor_temperature)
        ) / p.tau_room_min
        return np.array(
            [T_room + (dT_room + disturbance_rate) * dt_min, T_rad + dT_rad * dt_min]
        )

    def _affine_step(
        self,
        u: float,
        outdoor_temperature: float,
        dt_min: float,
        disturbance_rate: float = 0.0,
    ) -> FloatArray:
        """Return one Euler step of ``dt_min`` as an augmented affine matrix.

        The 3×3 result ``[[A, c], [0, 1]]`` maps ``[T_room, T_rad, 1]`` the
        way :meth:`_euler_step` does: under a fixed valve fraction the drive
        ``u·(T_water − T_rad)`` is affine in the state, so one step is
        ``x ↦ A·x + c``. The disturbance rate (K/min) adds to the room's
        offset.
        """
        p = self.params
        u_clamped = max(0.0, min(1.0, u))
        rad_rate = dt_min / p.tau_rad_min
        room_rate = dt_min / p.tau_room_min
        drive = p.gain_heater * u_clamped
        return np.array(
            [
                [
                    1.0 - room_rate * (p.coupling_rad_room + 1.0),
                    room_rate * p.coupling_rad_room,
                    room_rate * outdoor_temperature + disturbance_rate * dt_min,
                ],
                [
                    rad_rate,
                    1.0 - rad_rate * (1.0 + drive),
                    rad_rate * drive * p.T_water,
                ],
                [0.0, 0.0, 1.0],
            ]
        )

    @property
    def settling_time_s(self) -> float:
        """Return the span after which the state sits on its fixed point."""
        p = self.params
        slowest_min = p.tau_room_min + (1.0 + p.coupling_rad_room) * p.tau_rad_min
        return SETTLING_TIME_CONSTANTS * slowest_min * 60.0

    def _substeps(self, dt_s: float | None) -> tuple[int, float]:
        """Return the count and length (min) of the sub-steps covering ``dt_s``.

        An interval beyond :attr:`settling_time_s` is covered only up to it.
        """
        total_s = self.dt_s if dt_s is None else max(0.0, dt_s)
        total_s = min(total_s, self.settling_time_s)
        n_steps = max(1, int(np.ceil(total_s / max(self.dt_s, 1e-9))))
        return n_steps, (total_s / n_steps) / 60.0

    def linearised_system(
        self, T_outdoor: float, T_rad_op: float, dt_s: float | None = None
    ) -> tuple[FloatArray, FloatArray, FloatArray]:
        """Return ``(A, B, d)`` for ``x_{k+1} = A·x + B·u + d``.

        The Jacobian is constant in ``x`` (the plant is linear) but ``B``
        depends on the radiator operating point because of the bilinear
        ``u·(T_water − T_rad)`` term — we evaluate at ``T_rad_op``.
        """
        p = self.params
        # The MPC optimiser deliberately uses a fixed coarse grid, while the
        # observer must advance by the *actual* elapsed time between sensor
        # updates. A direct Euler step over a long sensor gap destabilises the
        # faster radiator state, so compose nominal-sized substeps into one
        # equivalent affine transition instead.
        n_steps, dt_min = self._substeps(dt_s)
        a_rad_room = dt_min / p.tau_rad_min
        a_rad_rad = 1.0 - dt_min / p.tau_rad_min
        b_rad = dt_min * p.gain_heater * (p.T_water - T_rad_op) / p.tau_rad_min
        a_room_room = 1.0 - dt_min * (p.coupling_rad_room + 1.0) / p.tau_room_min
        a_room_rad = dt_min * p.coupling_rad_room / p.tau_room_min
        d_room = dt_min * T_outdoor / p.tau_room_min
        # One sub-step acts on ``[T_room, T_rad, u, 1]`` as the augmented
        # matrix ``[[A, B, d], [0, 1, 0], [0, 0, 1]]``; its n-th power holds
        # ``A^n`` and the accumulated ``Σ A^k·B`` and ``Σ A^k·d`` of the
        # composed transition. Repeated squaring keeps a long sensor gap at
        # a few matrix products instead of one product per sub-step.
        step = np.array(
            [
                [a_room_room, a_room_rad, 0.0, d_room],
                [a_rad_room, a_rad_rad, b_rad, 0.0],
                [0.0, 0.0, 1.0, 0.0],
                [0.0, 0.0, 0.0, 1.0],
            ]
        )
        transition = np.linalg.matrix_power(step, n_steps)
        n = self.state_dim
        A = transition[:n, :n].copy()
        B = transition[:n, n : n + 1].copy()
        d = transition[:n, n + 1].copy()
        return A, B, d

    def steady_radiator_temperature(
        self, T_setpoint: float, T_outdoor: float, D_hat_K_per_min: float = 0.0
    ) -> float:
        """Return the radiator temperature that holds ``T_setpoint`` at steady state.

        From the room heat-loss balance: the loss the radiator must cover is
        ``(T_setpoint − T_outdoor) − D̂·τ_room``, and dividing by the radiator↔room
        coupling gives the radiator overshoot above setpoint.
        """
        p = self.params
        loss_K = (T_setpoint - T_outdoor) - D_hat_K_per_min * p.tau_room_min
        return T_setpoint + loss_K / max(p.coupling_rad_room, 1e-6)

    def hottest_radiator_temperature(self, room_temperature: float) -> float:
        """Return the radiator temperature a fully open valve holds.

        The radiator balance at ``u = 1`` with the room at
        ``room_temperature``: ``gain·(T_water − T_rad) = T_rad − T_room``.
        """
        p = self.params
        g = p.gain_heater
        return (g * p.T_water + room_temperature) / (g + 1.0)

    def steady_input(
        self, T_setpoint: float, T_outdoor: float, D_hat_K_per_min: float = 0.0
    ) -> float:
        """Return the valve fraction that holds ``T_setpoint`` at steady state.

        Solves the RC2 fixed point: the heat-loss balance fixes the radiator
        temperature, which fixes the valve fraction. The result is **not**
        clamped to ``[0, 1]`` — callers saturate it or test it for feasibility.
        A setpoint that needs a radiator at or above the supply water is out of
        reach at any valve opening and returns ``math.inf``.

        Parameters
        ----------
        T_setpoint : float
            Target room temperature.
        T_outdoor : float
            Outdoor temperature driving the loss term.
        D_hat_K_per_min : float, optional
            Estimated lumped disturbance (K/min); subtracted from the loss.

        Returns
        -------
        float
            Steady-state valve fraction (unclamped); ``math.inf`` when no
            valve fraction holds the setpoint.
        """
        p = self.params
        T_rad_ss = self.steady_radiator_temperature(
            T_setpoint, T_outdoor, D_hat_K_per_min
        )
        heat_demand_K = T_rad_ss - T_setpoint
        valve_drive = p.gain_heater * (p.T_water - T_rad_ss)
        if valve_drive <= 0.0:
            # The radiator would have to reach the supply water: a heat demand
            # is unreachable, no demand is held with the valve shut.
            return math.inf if heat_demand_K > 0.0 else 0.0
        return heat_demand_K / valve_drive
