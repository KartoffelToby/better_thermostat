"""Lumped-RC thermal plant simulator (RC2 / RC3 + optional pipe transport delay).

RC2 mode (``tau_wall_min == 0``):

    dT_rad/dt  = (1 / tau_rad_min) * (
        gain_heater * u * (T_water - T_rad)
        - (T_rad - T_room)
    )
    dT_room/dt = (1 / tau_room_min) * (
        coupling_rad_room * (T_rad - T_room)
        - (T_room - T_outdoor)
    ) + Q_K_per_min

RC3 mode (``tau_wall_min > 0``):

    dT_rad/dt  = (1 / tau_rad_min) * (
        gain_heater * u * (T_water - T_rad)
        - (T_rad - T_room)
    )
    dT_room/dt = (1 / tau_room_min) * (
        coupling_rad_room * (T_rad - T_room)
        - r_room_wall * (T_room - T_wall)
    ) + Q_K_per_min
    dT_wall/dt = (1 / tau_wall_min) * (
        r_room_wall * (T_room - T_wall)
        - (T_wall - T_outdoor)
    )

The RC3 mode introduces a slow wall thermal mass between the room and the
outdoor. Heat now flows ``Room → Wall → Outdoor`` instead of directly to
outdoor, giving the room a long-tail "thermal coast" after the heater
stops — closer to real residential buildings (Bacher & Madsen 2011,
ISO 52016-1).

Pipe-transport delay: when ``valve_command_delay_s > 0`` the radiator
does not see the *current* commanded ``u`` but the command from
``valve_command_delay_s`` ago. Models the boiler → radiator transport
lag (typically 30 s – 3 min; Burford & Madsen 2019).

Integration uses explicit Euler with a step size that the caller chooses.
The stiffest node is the radiator, whose update rate is
``(gain_heater * u + 1) / tau_rad_min``; explicit Euler requires
``dt_min * (gain_heater * u + 1) / tau_rad_min < 2``, and at most 1 for
steps that approach the radiator's target without overshooting it. A
larger heater gain or a shorter radiator time constant needs a
proportionally smaller step; the fitted rooms meet the bound of 1 at
60 s with the valve open (``tests/test_rooms.py``).

u is in [0, 1]; Q_K_per_min is an external disturbance heat-rate (K/min)
that already includes the room thermal capacity.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, replace
import math
from typing import Protocol


@dataclass
class PlantParams:
    """Thermal parameters of a lumped-RC plant.

    With ``tau_wall_min <= 0`` the plant is RC2 (room + radiator). Setting
    ``tau_wall_min > 0`` enables the RC3 wall layer.
    """

    tau_room_min: float = 240.0
    tau_rad_min: float = 15.0
    gain_heater: float = 0.5
    coupling_rad_room: float = 1.0
    T_water: float = 65.0
    # RC3 wall layer (opt-in via ``tau_wall_min > 0``).
    tau_wall_min: float = 0.0
    r_room_wall: float = 1.0
    # Pipe transport delay (seconds) between commanded u and the u seen
    # at the radiator. ``0`` disables the delay.
    valve_command_delay_s: float = 0.0

    def __post_init__(self) -> None:
        """Reject non-physical parameters that would crash ``step``.

        Raises
        ------
        ValueError
            If a parameter is not finite, a time constant or gain that
            the integrator relies on is not positive, or the wall layer
            / pipe delay is negative.
        """
        for name in (
            "tau_room_min",
            "tau_rad_min",
            "gain_heater",
            "coupling_rad_room",
            "T_water",
            "tau_wall_min",
            "r_room_wall",
            "valve_command_delay_s",
        ):
            value = getattr(self, name)
            if not math.isfinite(value):
                raise ValueError(f"PlantParams {name} must be finite, got {value}")
        if self.tau_room_min <= 0.0 or self.tau_rad_min <= 0.0:
            raise ValueError(
                "PlantParams tau_room_min and tau_rad_min must be > 0, got "
                f"tau_room_min={self.tau_room_min}, tau_rad_min={self.tau_rad_min}"
            )
        if self.gain_heater <= 0.0 or self.coupling_rad_room <= 0.0:
            raise ValueError(
                "PlantParams gain_heater and coupling_rad_room must be > 0, got "
                f"gain_heater={self.gain_heater}, "
                f"coupling_rad_room={self.coupling_rad_room}"
            )
        if self.tau_wall_min < 0.0:
            raise ValueError(
                f"PlantParams tau_wall_min must be >= 0, got {self.tau_wall_min}"
            )
        if self.tau_wall_min > 0.0 and self.r_room_wall <= 0.0:
            raise ValueError(
                f"PlantParams r_room_wall must be > 0 in RC3 mode, got {self.r_room_wall}"
            )
        if self.valve_command_delay_s < 0.0:
            raise ValueError(
                "PlantParams valve_command_delay_s must be >= 0, got "
                f"{self.valve_command_delay_s}"
            )


@dataclass
class PlantState:
    """Mutable simulator state.

    ``T_wall`` is only meaningful in RC3 mode; in RC2 mode it stays at
    whatever value it was initialised to. The plant initialises it to the
    room temperature if the caller leaves it ``None``.
    """

    T_room: float
    T_rad: float
    T_wall: float | None = None


def wall_temperature_at_rest(
    r_room_wall: float, T_room: float, T_outdoor: float
) -> float:
    """Return the wall temperature that holds still while the room sits at ``T_room``.

    The wall passes on to outdoor what it takes from the room:
    ``r_room_wall * (T_room - T_wall) = T_wall - T_outdoor``. A scenario
    that starts a room at a temperature starts its wall here, as after a
    long time at that temperature; an RC2 plant has no wall and ignores it.
    """
    return (r_room_wall * T_room + T_outdoor) / (1.0 + r_room_wall)


class RoomLosses(Protocol):
    """The parameters a room loses heat to outdoor through."""

    tau_room_min: float
    tau_wall_min: float
    r_room_wall: float


def steady_loss_rate_per_min(params: RoomLosses) -> float:
    """Return the room's steady-state heat loss per K of room-to-outdoor difference.

    In room-K per minute per K: the heat that holds the room 1 K warmer
    once the wall has followed, ``1 / tau_room_min`` on an RC2 plant and
    ``r / (1 + r) / tau_room_min`` with the wall in series on an RC3 one
    (:func:`wall_temperature_at_rest`).
    """
    if params.tau_wall_min <= 0.0:
        return 1.0 / params.tau_room_min
    r = params.r_room_wall
    return r / (1.0 + r) / params.tau_room_min


def heat_to_hold_warmer_K(params: RoomLosses, duration_min: float) -> float:
    """Return the heat that warms the room 1 K above its held state and holds it there.

    In room-K, the unit of ``MetricValues.delivered_heat_K``, over
    ``duration_min`` from a state at rest: the 1 K that warms the air, the
    extra loss to outdoor, and on an RC3 plant the heat that warms the wall
    on its way to its new rest. The room holds ``ΔT = 1`` from the start,
    so the wall's excess relaxes to ``r / (1 + r)`` at the rate
    ``(1 + r) / tau_wall_min`` and the room loses ``r (1 - wall excess) /
    tau_room_min``; integrated::

        1 + r / (1 + r) · D / tau_room
          + (r / (1 + r))² · tau_wall / tau_room · (1 - exp(-(1 + r) D / tau_wall))

    On an RC2 plant it is ``1 + D / tau_room``. The rate it tends to is
    :func:`steady_loss_rate_per_min`.
    """
    if duration_min <= 0.0:
        return 1.0
    if params.tau_wall_min <= 0.0:
        return 1.0 + duration_min / params.tau_room_min
    r = params.r_room_wall
    share = r / (1.0 + r)
    wall_charge = (
        share**2
        * params.tau_wall_min
        / params.tau_room_min
        * -math.expm1(-(1.0 + r) * duration_min / params.tau_wall_min)
    )
    return 1.0 + share * duration_min / params.tau_room_min + wall_charge


def holding_state(
    params: PlantParams,
    T_room: float,
    T_outdoor: float,
    flow_temperature: float | None = None,
    Q_K_per_min: float = 0.0,
) -> tuple[PlantState, float]:
    """Return the steady state that holds the room at ``T_room``, and its valve.

    The wall sits at rest, the radiator gives the room exactly what it
    loses (less the disturbance ``Q_K_per_min``), and the valve fraction
    keeps the radiator there: nothing moves while the inputs stay put.
    ``flow_temperature`` replaces ``params.T_water``. Water colder than
    the radiator takes heat out of it, as in :meth:`TwoStatePlant.step`,
    so an open valve also holds a room that gains more than it loses.
    Where no valve holds ``T_room``, the state is where the fully open or
    the closed valve leaves the room, whichever is nearer, and the room
    sits below or above ``T_room``.
    """
    p = params
    T_water = p.T_water if flow_temperature is None else flow_temperature
    # Share of the room-to-outdoor difference the room loses in steady
    # state: through the wall at rest in RC3, directly in RC2.
    loss_share = p.r_room_wall / (1.0 + p.r_room_wall) if p.tau_wall_min > 0.0 else 1.0
    T_rad = (
        T_room
        + (loss_share * (T_room - T_outdoor) - Q_K_per_min * p.tau_room_min)
        / p.coupling_rad_room
    )
    # The radiator's balance, both sides signed: what it gives the room,
    # and what the water gives it per unit of valve fraction.
    to_room = T_rad - T_room
    from_water = p.gain_heater * (T_water - T_rad)
    if to_room == 0.0:
        u = 0.0
    elif from_water == 0.0:
        # A radiator at the flow temperature takes nothing at any valve.
        u = math.inf
    else:
        u = to_room / from_water
    if not 0.0 <= u <= 1.0:
        closed = state_at_valve(p, 0.0, T_outdoor, flow_temperature, Q_K_per_min)
        opened = state_at_valve(p, 1.0, T_outdoor, flow_temperature, Q_K_per_min)
        if abs(opened.T_room - T_room) < abs(closed.T_room - T_room):
            return opened, 1.0
        return closed, 0.0
    T_wall = (
        wall_temperature_at_rest(p.r_room_wall, T_room, T_outdoor)
        if p.tau_wall_min > 0.0
        else T_room
    )
    return PlantState(T_room=T_room, T_rad=T_rad, T_wall=T_wall), u


def state_at_valve(
    params: PlantParams,
    u: float,
    T_outdoor: float,
    flow_temperature: float | None = None,
    Q_K_per_min: float = 0.0,
) -> PlantState:
    """Return the steady state the valve fraction ``u`` holds, the wall at rest.

    ``flow_temperature`` replaces ``params.T_water``.
    """
    p = params
    T_water = p.T_water if flow_temperature is None else flow_temperature
    loss_share = p.r_room_wall / (1.0 + p.r_room_wall) if p.tau_wall_min > 0.0 else 1.0
    # The radiator passes on k of the water's excess over the room.
    k = p.gain_heater * u / (1.0 + p.gain_heater * u)
    transfer = p.coupling_rad_room * k
    T_room = (
        transfer * T_water + loss_share * T_outdoor + Q_K_per_min * p.tau_room_min
    ) / (transfer + loss_share)
    T_rad = T_room + k * (T_water - T_room)
    T_wall = (
        wall_temperature_at_rest(p.r_room_wall, T_room, T_outdoor)
        if p.tau_wall_min > 0.0
        else T_room
    )
    return PlantState(T_room=T_room, T_rad=T_rad, T_wall=T_wall)


# --- Room profiles ---

# Measured RC3 rooms: RC3 fits to radiator-heated rooms of the IDEAL
# Household Energy Dataset (Pullinger et al. 2021, Scientific Data 8:146;
# doi:10.7488/ds/2836, CC BY 4.0), one profile per fifth of the fitted
# rooms from fast to slow. The radiator side (tau_rad_min, gain_heater,
# T_water) is assumed. DESIGN.md §8 gives the method and its limits.
PROFILE_MEASURED_P10 = PlantParams(
    tau_room_min=263.5,
    tau_rad_min=15.0,
    gain_heater=2.0,
    coupling_rad_room=0.549,
    T_water=65.0,
    tau_wall_min=3166.0,
    r_room_wall=1.089,
)

PROFILE_MEASURED_P30 = PlantParams(
    tau_room_min=753.8,
    tau_rad_min=15.0,
    gain_heater=2.0,
    coupling_rad_room=1.256,
    T_water=65.0,
    tau_wall_min=3439.0,
    r_room_wall=7.667,
)

PROFILE_MEASURED_P50 = PlantParams(
    tau_room_min=703.6,
    tau_rad_min=15.0,
    gain_heater=2.0,
    coupling_rad_room=1.129,
    T_water=65.0,
    tau_wall_min=4378.0,
    r_room_wall=6.956,
)

PROFILE_MEASURED_P70 = PlantParams(
    tau_room_min=1060.2,
    tau_rad_min=15.0,
    gain_heater=2.0,
    coupling_rad_room=0.911,
    T_water=65.0,
    tau_wall_min=4528.0,
    r_room_wall=9.176,
)

PROFILE_MEASURED_P90 = PlantParams(
    tau_room_min=1312.4,
    tau_rad_min=15.0,
    gain_heater=2.0,
    coupling_rad_room=1.012,
    T_water=65.0,
    tau_wall_min=8760.0,
    r_room_wall=8.831,
)


# --- Heat-source and emitter variants ---
#
# Each keeps the median measured room and wall (PROFILE_MEASURED_P50) and
# assumes its emitter or heat source. Where the emitter differs, its
# radiator-to-room coupling is the median room's coupling times the ratio
# that emitter has to a boiler-sized panel radiator.


def _on_the_median_room(
    *,
    tau_rad_min: float = PROFILE_MEASURED_P50.tau_rad_min,
    gain_heater: float = PROFILE_MEASURED_P50.gain_heater,
    coupling_ratio: float = 1.0,
    T_water: float = PROFILE_MEASURED_P50.T_water,
    valve_command_delay_s: float = 0.0,
) -> PlantParams:
    """Return the median measured room with an assumed emitter or heat source."""
    return replace(
        PROFILE_MEASURED_P50,
        tau_rad_min=tau_rad_min,
        gain_heater=gain_heater,
        coupling_rad_room=PROFILE_MEASURED_P50.coupling_rad_room * coupling_ratio,
        T_water=T_water,
        valve_command_delay_s=valve_command_delay_s,
    )


# Underfloor heating: a slow, low-temperature emitter (no measured data:
# the dataset's rooms are all radiator-heated). Its coupling is 0.8 of a
# panel radiator's.
PROFILE_UNDERFLOOR = _on_the_median_room(
    tau_rad_min=60.0, gain_heater=2.5, coupling_ratio=0.8, T_water=45.0
)

# A panel radiator sized for a -15 °C design outdoor temperature: 1.4x the
# coupling holds 21 °C at -15 °C with the valve about 41 % open, where the
# median room's own radiator needs 86 %.
PROFILE_COLD_CLIMATE = _on_the_median_room(coupling_ratio=1.4)

# Heat-pump / low-temperature supply at about 42 °C instead of 65 °C on
# the same radiator, which halves the heating power at a full valve.
PROFILE_BOILER_LIMITED = _on_the_median_room(T_water=42.0)

# Heat pump on a heating curve: radiators sized for low flow temperatures,
# three times the panel radiator's coupling, so that 40 °C flow holds
# 21 °C at -10 °C outdoor with the valve about 36 % open. ``T_water`` is
# the nominal flow temperature the radiator is sized for; a scenario's
# flow temperature schedule moves the real one.
PROFILE_HEAT_PUMP_CURVE = _on_the_median_room(coupling_ratio=3.0, T_water=35.0)

# A 120 s transport delay between the valve and the radiator, as after a
# long idle the pipe first has to fill with hot water.
PROFILE_PIPE_DELAY = _on_the_median_room(valve_command_delay_s=120.0)


class TwoStatePlant:
    """Lumped-RC thermal plant.

    Two internal states by default, three when the RC3 wall layer is
    enabled via ``params.tau_wall_min > 0``. The plant owns its mutable
    state. The caller drives it forward in time via :meth:`step`.
    """

    def __init__(
        self, params: PlantParams, initial: PlantState, initial_u: float | None = None
    ) -> None:
        self.params = params
        # The valve fraction the pipe has carried before the first step; the
        # delay line starts full of it. ``None`` fills it with the first
        # command instead.
        self._initial_u = initial_u
        # Default T_wall to T_room when not provided. Important for RC3.
        wall = initial.T_wall if initial.T_wall is not None else initial.T_room
        self.state = PlantState(T_room=initial.T_room, T_rad=initial.T_rad, T_wall=wall)
        # Pipe-delay buffer is allocated lazily on the first step() call,
        # once we know the simulator's step size.
        self._u_delay_buffer: deque[float] = deque()
        self._u_buffer_target_len: int = 0
        # Step size captured when the delay buffer is sized; the modelled
        # transport delay is only correct while dt_s stays constant.
        self._delay_dt_s: float | None = None

    @property
    def heat_to_room_K_per_min(self) -> float:
        """Heat the radiator currently delivers to the room, in room-K/min.

        This is the radiator term of ``dT_room/dt``: the rate at which the
        radiator alone would raise the room air temperature.
        """
        p = self.params
        s = self.state
        return p.coupling_rad_room * (s.T_rad - s.T_room) / p.tau_room_min

    def flows_in_transit(self, dt_s: float) -> list[float]:
        """Return the valve fractions the radiator sees over the next steps, oldest first.

        With a pipe delay the radiator sees each command
        ``valve_command_delay_s`` late, so the commands already in the pipe
        fix what it sees until a new one arrives. Empty without a delay.
        Before the first step the pipe holds the flow it started with, or
        ``0`` where the first command will fill it.
        """
        if self.params.valve_command_delay_s <= 0.0:
            return []
        if self._u_buffer_target_len:
            return list(self._u_delay_buffer)
        length = max(1, round(self.params.valve_command_delay_s / dt_s))
        return [0.0 if self._initial_u is None else self._initial_u] * length

    def step(
        self,
        dt_s: float,
        u: float,
        T_outdoor: float,
        Q_K_per_min: float = 0.0,
        flow_temperature: float | None = None,
        heat_delivered: bool = True,
    ) -> PlantState:
        """Advance the plant by ``dt_s`` seconds. Returns the new state.

        ``flow_temperature`` replaces ``params.T_water`` for this step, as a
        heating curve moves it with the outdoor temperature. While
        ``heat_delivered`` is ``False`` no heating water flows, as while a
        heat pump heats hot water: the radiator only gives off what it holds,
        whatever the valve.
        """
        if dt_s <= 0.0:
            return self.state

        dt_min = dt_s / 60.0
        p = self.params
        s = self.state
        u_clamped = max(0.0, min(1.0, u))

        # Apply pipe-transport delay: the radiator sees u from a few seconds
        # ago, not the just-commanded value.
        if p.valve_command_delay_s > 0.0:
            if self._u_buffer_target_len == 0:
                self._delay_dt_s = dt_s
                self._u_buffer_target_len = max(
                    1, round(p.valve_command_delay_s / dt_s)
                )
                # Prime the buffer with what the pipe carried before the
                # run, so the first ``delay`` steps are not artificially zero.
                primed = u_clamped if self._initial_u is None else self._initial_u
                self._u_delay_buffer.extend([primed] * self._u_buffer_target_len)
            elif self._delay_dt_s is not None and abs(dt_s - self._delay_dt_s) > 1e-9:
                raise ValueError(
                    "TwoStatePlant with valve_command_delay_s requires a constant "
                    f"dt_s; buffer was sized for {self._delay_dt_s} s but got {dt_s} s"
                )
            self._u_delay_buffer.append(u_clamped)
            u_clamped = self._u_delay_buffer.popleft()

        # Radiator dynamics — identical in RC2 and RC3.
        T_water = p.T_water if flow_temperature is None else flow_temperature
        heat_in = (
            p.gain_heater * u_clamped * (T_water - s.T_rad) if heat_delivered else 0.0
        )
        dT_rad = (heat_in - (s.T_rad - s.T_room)) / p.tau_rad_min

        if p.tau_wall_min > 0.0:
            # RC3 dynamics: room exchanges with the wall instead of outdoor.
            wall = s.T_wall if s.T_wall is not None else s.T_room

            dT_room = (
                p.coupling_rad_room * (s.T_rad - s.T_room)
                - p.r_room_wall * (s.T_room - wall)
            ) / p.tau_room_min

            dT_wall = (
                p.r_room_wall * (s.T_room - wall) - (wall - T_outdoor)
            ) / p.tau_wall_min

            s.T_rad += dT_rad * dt_min
            s.T_room += (dT_room + Q_K_per_min) * dt_min
            s.T_wall = wall + dT_wall * dt_min
        else:
            # RC2 dynamics: room exchanges directly with outdoor.
            dT_room = (
                p.coupling_rad_room * (s.T_rad - s.T_room) - (s.T_room - T_outdoor)
            ) / p.tau_room_min

            s.T_rad += dT_rad * dt_min
            s.T_room += (dT_room + Q_K_per_min) * dt_min

        return s
