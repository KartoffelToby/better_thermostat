"""Multi-TRV plant model.

N parallel radiators feed one room. Each radiator has its own valve
position, gain and room-coupling; each sits behind a TRV of its own
(:class:`TrvGroup`), whose valve turns a command into its flow.

The room equation is identical to :class:`TwoStatePlant` — heat in from
all radiators, heat out to outdoor (RC2) or to a wall mass that loses it
to outdoor (RC3, ``tau_wall_min > 0``), plus an optional disturbance term.
"""

from __future__ import annotations

from dataclasses import dataclass, field, replace
import math

from .actuator import Actuator, ActuatorParams
from .plant import PlantParams, wall_temperature_at_rest


@dataclass
class MultiTrvPlantParams:
    """Thermal parameters for N radiators feeding one room."""

    n_trvs: int = 3
    tau_room_min: float = 480.0
    tau_rad_min: float = 15.0
    gain_heaters: list[float] = field(default_factory=lambda: [2.0, 2.0, 2.0])
    coupling_rad_room: list[float] = field(default_factory=lambda: [1.0, 1.0, 1.0])
    T_water: float = 65.0
    # RC3 wall layer (opt-in via ``tau_wall_min > 0``), as in ``PlantParams``.
    tau_wall_min: float = 0.0
    r_room_wall: float = 1.0

    def __post_init__(self) -> None:
        """Reject non-physical parameters that would crash the integrator.

        Raises
        ------
        ValueError
            If ``n_trvs`` is not positive, a time constant the integrator
            divides by is not positive, or a wall layer has no positive
            room-wall coupling.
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


@dataclass(frozen=True)
class TrvGroup:
    """Radiators sharing one room, each behind a TRV with its own valve.

    ``valves[i]`` turns the command TRV ``i`` receives into the flow
    through radiator ``i``.
    """

    plant: MultiTrvPlantParams
    valves: tuple[ActuatorParams, ...]

    def __post_init__(self) -> None:
        """Reject a group whose valves do not match its radiators.

        Raises
        ------
        ValueError
            If there is not one valve per radiator.
        """
        if len(self.valves) != self.plant.n_trvs:
            raise ValueError(
                f"TrvGroup has {len(self.valves)} valves for "
                f"{self.plant.n_trvs} radiators"
            )


@dataclass(frozen=True)
class TrvLayout:
    """How a room's radiator is split over the TRVs of a group.

    Per radiator: its share of the room's radiator-room coupling (the
    shares sum to 1, so the group gives the room what its single radiator
    gave), its heater gain relative to the room's, and the command below
    which its TRV keeps the valve shut.
    """

    coupling_shares: tuple[float, ...]
    gain_factors: tuple[float, ...]
    deadband_percents: tuple[float, ...]


#: The layouts a multi-TRV matrix runs, all assumed: three equal
#: radiators; a small radiator with a weak valve in a cold corner, a
#: middle one and a large one with a strong valve; and three equal
#: radiators whose middle TRV ignores commands below 22 %, as a Sonoff
#: TRVZB before firmware 1.3 does.
TRV_LAYOUTS: dict[str, TrvLayout] = {
    "symmetric": TrvLayout((1 / 3, 1 / 3, 1 / 3), (1.0, 1.0, 1.0), (0.0, 0.0, 0.0)),
    "asymmetric": TrvLayout(
        (0.8 / 3, 1 / 3, 1.2 / 3), (0.75, 1.0, 1.25), (0.0, 0.0, 0.0)
    ),
    "heterogeneous": TrvLayout(
        (1 / 3, 1 / 3, 1 / 3), (1.0, 1.0, 1.0), (0.0, 22.0, 0.0)
    ),
}


def trv_group(room: PlantParams, valve: ActuatorParams, layout: str) -> TrvGroup:
    """Return the group that splits ``room``'s radiator by the named layout.

    The room, its wall, the radiators' time constant and the flow
    temperature are the room's; every TRV has ``valve`` plus its layout's
    deadband.

    Raises
    ------
    KeyError
        If ``layout`` names no :data:`TRV_LAYOUTS` entry.
    """
    shape = TRV_LAYOUTS[layout]
    n = len(shape.coupling_shares)
    return TrvGroup(
        plant=MultiTrvPlantParams(
            n_trvs=n,
            tau_room_min=room.tau_room_min,
            tau_rad_min=room.tau_rad_min,
            gain_heaters=[room.gain_heater * f for f in shape.gain_factors],
            coupling_rad_room=[
                room.coupling_rad_room * share for share in shape.coupling_shares
            ],
            T_water=room.T_water,
            tau_wall_min=room.tau_wall_min,
            r_room_wall=room.r_room_wall,
        ),
        valves=tuple(
            replace(valve, deadband_percent=max(valve.deadband_percent, deadband))
            for deadband in shape.deadband_percents
        ),
    )


def group_holding_state(
    group: TrvGroup,
    T_room: float,
    T_outdoor: float,
    flow_temperature: float | None = None,
    Q_K_per_min: float = 0.0,
) -> tuple[MultiTrvPlantState, tuple[float, ...]]:
    """Return the steady state that holds the room at ``T_room``, and each TRV's command.

    Every TRV gets the same command, as Better Thermostat sends a group's
    command to each of its TRVs, found by bisection. Where a deadband makes
    the heat jump past what the room needs as its TRV opens, the TRVs whose
    deadband is that high stay shut and the others hold the room alone:
    the highest deadband first, then the next lower one with them, until
    the open TRVs hold the room. Water colder than the room takes heat out
    of it, so opening the TRVs also holds a room that gains more than it
    loses. Where no command holds ``T_room``, the state is where the fully
    open or the closed valves leave the room, whichever is nearer, as
    :func:`plant.holding_state` does for one radiator.
    """
    return _holding_state(
        group, T_room, T_outdoor, flow_temperature, Q_K_per_min, one_command=False
    )


def shared_holding_state(
    group: TrvGroup,
    T_room: float,
    T_outdoor: float,
    flow_temperature: float | None = None,
    Q_K_per_min: float = 0.0,
) -> tuple[MultiTrvPlantState, float]:
    """Return the steady state one command to every TRV holds, and that command.

    The state a controller of the group can keep, which sends its one
    command to each TRV: :func:`group_holding_state` where that leaves no
    TRV shut on its own. Where a deadband makes the heat jump past what
    the room needs as its TRV opens, no command holds ``T_room``: the
    state is the one the last command below that deadband holds or the
    one the deadband itself holds, whichever leaves the room nearer
    ``T_room``.
    """
    state, commands = _holding_state(
        group, T_room, T_outdoor, flow_temperature, Q_K_per_min, one_command=True
    )
    return state, commands[0]


def _holding_state(
    group: TrvGroup,
    T_room: float,
    T_outdoor: float,
    flow_temperature: float | None,
    Q_K_per_min: float,
    one_command: bool,
) -> tuple[MultiTrvPlantState, tuple[float, ...]]:
    """Return :func:`group_holding_state`, or with ``one_command`` :func:`shared_holding_state`."""
    p = group.plant
    T_water = p.T_water if flow_temperature is None else flow_temperature
    rc3 = p.tau_wall_min > 0.0
    loss_share = p.r_room_wall / (1.0 + p.r_room_wall) if rc3 else 1.0
    needed = loss_share * (T_room - T_outdoor) - Q_K_per_min * p.tau_room_min
    # A steady state has no history for hysteresis to hold.
    actuators = [
        Actuator(replace(valve, hysteresis_percent=0.0)) for valve in group.valves
    ]
    deadbands = [valve.deadband_percent for valve in group.valves]
    nothing_shut = [False] * len(deadbands)

    def _commands(command: float, shut: list[bool]) -> list[float]:
        return [0.0 if closed else command for closed in shut]

    def _transfer(commands: list[float]) -> float:
        # Each radiator passes on k of the water's excess over the room in
        # steady state; the room takes the coupling-weighted sum.
        total = 0.0
        for c, gain, actuator, command in zip(
            p.coupling_rad_room, p.gain_heaters, actuators, commands, strict=True
        ):
            g = gain * actuator.flow_for(command)
            total += c * g / (1.0 + g)
        return total

    def _held(commands: list[float]) -> float:
        transfer = _transfer(commands)
        return (
            transfer * T_water + loss_share * T_outdoor + Q_K_per_min * p.tau_room_min
        ) / (transfer + loss_share)

    closed = _commands(0.0, nothing_shut)
    opened = _commands(100.0, nothing_shut)
    # Water colder than the room at rest takes heat out of it: opening a
    # valve then cools the room, and the room needs less than no heat.
    cools = _held(opened) < _held(closed)

    def _short(commands: list[float]) -> bool:
        # Whether the valves have to open further to bring the room to T_room.
        surplus = _transfer(commands) * (T_water - T_room) - needed
        return surplus > 0.0 if cools else surplus < 0.0

    def _around(shut: list[bool]) -> tuple[list[float], list[float]]:
        # The last command that leaves the room short of T_room, and the
        # least that brings it there.
        low, high = 0.0, 100.0
        for _ in range(60):
            mid = (low + high) / 2.0
            if _short(_commands(mid, shut)):
                low = mid
            else:
                high = mid
        return _commands(low, shut), _commands(high, shut)

    def _holds(commands: list[float]) -> bool:
        return math.isclose(_held(commands), T_room, abs_tol=1e-6)

    if not _short(closed):
        commands = closed
    elif _short(opened):
        commands = opened
    else:
        below, commands = _around(nothing_shut)
        if one_command:
            if not _holds(commands) and abs(_held(below) - T_room) < abs(
                _held(commands) - T_room
            ):
                commands = below
        else:
            for threshold in sorted({d for d in deadbands if d > 0.0}, reverse=True):
                if _holds(commands):
                    break
                shut = [deadband >= threshold for deadband in deadbands]
                if _short(_commands(100.0, shut)):
                    break
                _, commands = _around(shut)
    held = _held(commands)
    if math.isclose(held, T_room, abs_tol=1e-6):
        held = T_room
    T_wall = wall_temperature_at_rest(p.r_room_wall, held, T_outdoor) if rc3 else held
    T_rads = []
    for gain, actuator, command in zip(
        p.gain_heaters, actuators, commands, strict=True
    ):
        g = gain * actuator.flow_for(command)
        T_rads.append(held + g / (1.0 + g) * (T_water - held))
    return (
        MultiTrvPlantState(T_room=held, T_rads=T_rads, T_wall=T_wall),
        tuple(commands),
    )
