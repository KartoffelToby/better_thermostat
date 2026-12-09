"""Multi-TRV plant model.

N parallel radiators feed one room. Each radiator has its own valve
position, gain and room-coupling.

The room equation is identical to :class:`TwoStatePlant` — heat in from
all radiators, heat out to outdoor (RC2) or to a wall mass that loses it
to outdoor (RC3, ``tau_wall_min > 0``), plus an optional disturbance term.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .plant import PROFILE_MEASURED_P50


@dataclass
class MultiTrvPlantParams:
    """Thermal parameters for N radiators feeding one room."""

    n_trvs: int = 3
    tau_room_min: float = 480.0
    tau_rad_min: float = 15.0
    gain_heaters: list[float] = field(default_factory=lambda: [2.0, 2.0, 2.0])
    coupling_rad_room: list[float] = field(default_factory=lambda: [1.0, 1.0, 1.0])
    T_water: float = 65.0
    # Per-TRV deadband: commands strictly below this percent are zeroed
    # for that TRV. Empty list = no deadband. Models heterogeneous
    # hardware sharing one room (e.g. one Sonoff TRVZB pre-FW 1.3 with a
    # 22 % deadband mixed with two normal TRVs).
    deadband_pcts_per_trv: list[float] = field(default_factory=list)
    # RC3 wall layer (opt-in via ``tau_wall_min > 0``), as in ``PlantParams``.
    tau_wall_min: float = 0.0
    r_room_wall: float = 1.0

    def __post_init__(self) -> None:
        """Reject non-physical parameters that would crash the integrator.

        Raises
        ------
        ValueError
            If ``n_trvs`` is not positive, a time constant the integrator
            divides by is not positive, or a deadband percent is outside
            ``[0, 100]``.
        """
        if self.n_trvs < 1:
            raise ValueError(
                f"MultiTrvPlantParams n_trvs must be >= 1, got {self.n_trvs}"
            )
        if self.tau_room_min <= 0.0 or self.tau_rad_min <= 0.0:
            raise ValueError(
                "MultiTrvPlantParams tau_room_min and tau_rad_min must be > 0, got "
                f"tau_room_min={self.tau_room_min}, tau_rad_min={self.tau_rad_min}"
            )
        if self.tau_wall_min < 0.0 or (
            self.tau_wall_min > 0.0 and self.r_room_wall <= 0.0
        ):
            raise ValueError(
                "MultiTrvPlantParams needs tau_wall_min >= 0 and, with a wall, "
                f"r_room_wall > 0, got tau_wall_min={self.tau_wall_min}, "
                f"r_room_wall={self.r_room_wall}"
            )
        if any(not 0.0 <= d <= 100.0 for d in self.deadband_pcts_per_trv):
            raise ValueError(
                "MultiTrvPlantParams deadband_pcts_per_trv must be within [0, 100], "
                f"got {self.deadband_pcts_per_trv}"
            )


@dataclass
class MultiTrvPlantState:
    """Mutable simulator state for a multi-TRV plant.

    ``T_wall`` only matters with a wall layer; the plant starts it at the
    room temperature when it is ``None``.
    """

    T_room: float
    T_rads: list[float]
    T_wall: float | None = None


class MultiTrvPlant:
    """Two-state-style plant generalised to N parallel radiators."""

    def __init__(
        self, params: MultiTrvPlantParams, initial: MultiTrvPlantState
    ) -> None:
        if len(initial.T_rads) != params.n_trvs:
            raise ValueError(
                f"initial.T_rads has {len(initial.T_rads)} entries, "
                f"params.n_trvs is {params.n_trvs}"
            )
        if len(params.gain_heaters) != params.n_trvs:
            raise ValueError("gain_heaters length must equal n_trvs")
        if len(params.coupling_rad_room) != params.n_trvs:
            raise ValueError("coupling_rad_room length must equal n_trvs")
        if params.deadband_pcts_per_trv and (
            len(params.deadband_pcts_per_trv) != params.n_trvs
        ):
            raise ValueError(
                "deadband_pcts_per_trv must be empty or have length n_trvs"
            )
        self.params = params
        self.state = MultiTrvPlantState(
            T_room=initial.T_room,
            T_rads=list(initial.T_rads),
            T_wall=initial.T_room if initial.T_wall is None else initial.T_wall,
        )

    @property
    def heat_to_room_K_per_min(self) -> float:
        """Heat all radiators currently deliver to the room, in room-K/min."""
        p = self.params
        s = self.state
        return (
            sum(
                p.coupling_rad_room[i] * (s.T_rads[i] - s.T_room)
                for i in range(p.n_trvs)
            )
            / p.tau_room_min
        )

    def step(
        self,
        dt_s: float,
        u_per_trv: list[float],
        T_outdoor: float,
        Q_K_per_min: float = 0.0,
        flow_temperature: float | None = None,
        heat_delivered: bool = True,
    ) -> MultiTrvPlantState:
        """Advance the plant by ``dt_s`` seconds. ``u_per_trv`` is one value in [0,1] per radiator.

        ``flow_temperature`` and ``heat_delivered`` act as in
        :meth:`TwoStatePlant.step`.
        """
        if dt_s <= 0.0:
            return self.state
        p = self.params
        s = self.state
        if len(u_per_trv) != p.n_trvs:
            raise ValueError(
                f"u_per_trv has {len(u_per_trv)} entries, expected {p.n_trvs}"
            )

        dt_min = dt_s / 60.0
        T_water = p.T_water if flow_temperature is None else flow_temperature
        dT_rads: list[float] = []
        Q_to_room = 0.0
        for i in range(p.n_trvs):
            u_i = max(0.0, min(1.0, u_per_trv[i]))
            if p.deadband_pcts_per_trv and (u_i * 100.0) < p.deadband_pcts_per_trv[i]:
                u_i = 0.0
            heat_in = (
                p.gain_heaters[i] * u_i * (T_water - s.T_rads[i])
                if heat_delivered
                else 0.0
            )
            heat_out = s.T_rads[i] - s.T_room
            dT_rad = (heat_in - heat_out) / p.tau_rad_min
            dT_rads.append(dT_rad)
            Q_to_room += p.coupling_rad_room[i] * (s.T_rads[i] - s.T_room)

        wall = s.T_room if s.T_wall is None else s.T_wall
        if p.tau_wall_min > 0.0:
            dT_room = (Q_to_room - p.r_room_wall * (s.T_room - wall)) / p.tau_room_min
            dT_wall = (
                p.r_room_wall * (s.T_room - wall) - (wall - T_outdoor)
            ) / p.tau_wall_min
            s.T_wall = wall + dT_wall * dt_min
        else:
            dT_room = (Q_to_room - (s.T_room - T_outdoor)) / p.tau_room_min

        for i in range(p.n_trvs):
            s.T_rads[i] += dT_rads[i] * dt_min
        s.T_room += (dT_room + Q_K_per_min) * dt_min
        return s


# --- Pre-tuned multi-TRV profiles ---
#
# Three panel radiators in the median measured room (PROFILE_MEASURED_P50):
# its room and wall, and each radiator coupled to the room as strongly as
# the single radiator there. The radiators themselves are assumed.

_ROOM = PROFILE_MEASURED_P50
_COUPLING = _ROOM.coupling_rad_room


PROFILE_MULTI_SYMMETRIC = MultiTrvPlantParams(
    n_trvs=3,
    tau_room_min=_ROOM.tau_room_min,
    tau_rad_min=15.0,
    gain_heaters=[2.0, 2.0, 2.0],
    coupling_rad_room=[_COUPLING, _COUPLING, _COUPLING],
    T_water=65.0,
    tau_wall_min=_ROOM.tau_wall_min,
    r_room_wall=_ROOM.r_room_wall,
)

PROFILE_MULTI_ASYMMETRIC = MultiTrvPlantParams(
    n_trvs=3,
    tau_room_min=_ROOM.tau_room_min,
    tau_rad_min=15.0,
    # One smaller radiator in a cold corner, one normal, one bigger near the
    # warmest area.
    gain_heaters=[1.5, 2.0, 2.5],
    coupling_rad_room=[0.8 * _COUPLING, _COUPLING, 1.2 * _COUPLING],
    T_water=65.0,
    tau_wall_min=_ROOM.tau_wall_min,
    r_room_wall=_ROOM.r_room_wall,
)


# Heterogeneous hardware: same parameters as SYMMETRIC, but the middle
# TRV is a Sonoff TRVZB pre-FW 1.3 with a 22 % internal deadband — small
# valve commands are completely ignored by that one TRV.
PROFILE_MULTI_HETEROGENEOUS = MultiTrvPlantParams(
    n_trvs=3,
    tau_room_min=_ROOM.tau_room_min,
    tau_rad_min=15.0,
    gain_heaters=[2.0, 2.0, 2.0],
    coupling_rad_room=[_COUPLING, _COUPLING, _COUPLING],
    T_water=65.0,
    deadband_pcts_per_trv=[2.0, 22.0, 2.0],
    tau_wall_min=_ROOM.tau_wall_min,
    r_room_wall=_ROOM.r_room_wall,
)


def multi_trv_holding_state(
    params: MultiTrvPlantParams,
    T_room: float,
    T_outdoor: float,
    flow_temperature: float | None = None,
    Q_K_per_min: float = 0.0,
) -> tuple[MultiTrvPlantState, float]:
    """Return the steady state that holds the room at ``T_room``, and its valve.

    Every radiator gets the same valve fraction, as BT sends a group's
    command to each of its TRVs. The fraction is found by bisection; a
    radiator whose deadband cuts in makes the heat jump, so where the
    needed heat falls inside that jump the state holds the room only
    nearly.

    Raises
    ------
    ValueError
        If the room needs no heat to sit above ``T_room``, or more than
        fully open valves give.
    """
    p = params
    if p.tau_wall_min > 0.0:
        T_wall = (p.r_room_wall * T_room + T_outdoor) / (1.0 + p.r_room_wall)
        loss = p.r_room_wall * (T_room - T_wall)
    else:
        T_wall = T_room
        loss = T_room - T_outdoor
    needed = loss - Q_K_per_min * p.tau_room_min
    T_water = p.T_water if flow_temperature is None else flow_temperature

    def _radiators(u: float) -> list[float]:
        T_rads = []
        for i in range(p.n_trvs):
            u_i = u
            if p.deadband_pcts_per_trv and u_i * 100.0 < p.deadband_pcts_per_trv[i]:
                u_i = 0.0
            g = p.gain_heaters[i] * u_i
            T_rads.append((T_room + g * T_water) / (1.0 + g))
        return T_rads

    def _heat(u: float) -> float:
        return sum(
            c * (T_rad - T_room)
            for c, T_rad in zip(p.coupling_rad_room, _radiators(u), strict=True)
        )

    if needed < 0.0 or _heat(1.0) < needed:
        raise ValueError(
            f"no valve holds {T_room} °C at {T_outdoor} °C outdoor in this group"
        )
    low, high = 0.0, 1.0
    for _ in range(60):
        mid = (low + high) / 2.0
        if _heat(mid) < needed:
            low = mid
        else:
            high = mid
    return (
        MultiTrvPlantState(T_room=T_room, T_rads=_radiators(high), T_wall=T_wall),
        high,
    )
