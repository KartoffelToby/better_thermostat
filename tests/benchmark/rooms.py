"""The rooms fitted to measured homes, split into training and holdout rooms.

Each row is one radiator-heated room of the IDEAL Household Energy
Dataset: Pullinger, M. et al. (2021), *The IDEAL household energy
dataset, electricity, gas, contextual sensor data and survey data for
255 UK homes*, Scientific Data 8:146; data at Edinburgh DataShare,
doi:10.7488/ds/2836, licensed CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/). The table holds the RC3
room and wall parameters fitted to it (DESIGN.md §8), not the data. The
radiator side (``tau_rad_min``, ``gain_heater``, ``T_water``) is assumed,
the same in every room, because the dataset measures no valve position
or heat flow.

All 56 fitted rooms are listed. Twenty are ``EXCLUDED``: sixteen need the
valve more than 90 % open, with the assumed radiator, to hold some
scenario's setpoint, and four fits end on a bound of the fit
(:data:`FIT_BOUNDS`). The other 36 are split by home into ``TRAIN`` and
``HOLDOUT`` rooms, as evenly as each fifth by ``t50`` allows; the split
is fixed. DESIGN.md §8 gives the reasons, the rule that picked the split
and how the two sides are used.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import statistics

from .plant import PlantParams


class RoomSet(StrEnum):
    """The side of the split a room is on, or that it is left out."""

    TRAIN = "train"
    HOLDOUT = "holdout"
    EXCLUDED = "excluded"


TRAIN = RoomSet.TRAIN
HOLDOUT = RoomSet.HOLDOUT
EXCLUDED = RoomSet.EXCLUDED

#: The range the fit searched for each room parameter, as (lower, upper):
#: the room's time constant and the wall's in minutes, the radiator's
#: coupling ``c`` and the wall's ``r`` as shares of the loss to outdoor.
FIT_BOUNDS: dict[str, tuple[float, float]] = {
    "tau_room_min": (3.0, 5000.0),
    "coupling_rad_room": (0.02, 50.0),
    "r_room_wall": (0.02, 50.0),
    "tau_wall_min": (60.0, 50000.0),
}

#: How close to a bound, relative to it, a fitted value counts as on it.
_ON_BOUND_RELATIVE = 0.02

#: The assumed radiator side, as in the five named measured rooms.
RADIATOR_TAU_MIN = 15.0
RADIATOR_GAIN = 2.0
FLOW_TEMPERATURE_C = 65.0


@dataclass(frozen=True)
class FittedRoom:
    """One fitted room.

    Attributes
    ----------
    home : int
        The dataset's home id.
    room : str
        The dataset's room name.
    plant : PlantParams
        The fitted room and wall with the assumed radiator side.
    t50_min : float
        Minutes the room needs to move halfway after a step in radiator
        temperature, from the fitted parameters.
    room_set : RoomSet
        The side of the split, or ``EXCLUDED``.
    """

    home: int
    room: str
    plant: PlantParams
    t50_min: float
    room_set: RoomSet

    @property
    def name(self) -> str:
        """Return the room's plant name, ``ideal_<home>_<room>``."""
        return f"ideal_{self.home}_{self.room}"


def _room(
    home: int,
    room: str,
    tau_room_min: float,
    coupling_rad_room: float,
    r_room_wall: float,
    tau_wall_min: float,
    t50_min: float,
    room_set: RoomSet,
) -> FittedRoom:
    return FittedRoom(
        home=home,
        room=room,
        plant=PlantParams(
            tau_room_min=tau_room_min,
            tau_rad_min=RADIATOR_TAU_MIN,
            gain_heater=RADIATOR_GAIN,
            coupling_rad_room=coupling_rad_room,
            T_water=FLOW_TEMPERATURE_C,
            tau_wall_min=tau_wall_min,
            r_room_wall=r_room_wall,
        ),
        t50_min=t50_min,
        room_set=room_set,
    )


#: Every fitted room, from the fastest to the slowest: home, room, τ_r min,
#: c, r, τ_w min, t50 min and the side of the split.
FITTED_ROOMS: tuple[FittedRoom, ...] = (
    _room(169, "hall1550", 220.7, 0.5172, 1.1291, 1011, 193, TRAIN),
    _room(175, "bedroom1641", 246.0, 0.6238, 1.1887, 16391, 202, HOLDOUT),
    _room(90, "bathroom960", 193.4, 0.3385, 0.8907, 11772, 223, EXCLUDED),
    _room(90, "bedroom959", 242.1, 0.4437, 1.0430, 2153, 236, EXCLUDED),
    _room(208, "bedroom1936", 192.9, 0.3925, 1.6179, 3608, 292, EXCLUDED),
    _room(168, "kitchen1534", 28.1, 0.0335, 0.0200, 1999, 368, EXCLUDED),
    _room(106, "bedroom1088", 345.8, 0.3380, 0.7555, 6911, 389, EXCLUDED),
    _room(73, "bathroom787", 220.8, 0.3354, 0.0200, 890, 431, EXCLUDED),
    _room(242, "bathroom2258", 771.8, 2.0534, 6.0322, 2123, 436, TRAIN),
    _room(169, "bathroom1548", 569.0, 0.8241, 3.3035, 1130, 452, TRAIN),
    _room(106, "bedroom1089", 940.0, 1.0730, 1.2729, 5742, 496, HOLDOUT),
    _room(168, "bedroom1538", 31.7, 0.0203, 0.0200, 4272, 554, EXCLUDED),
    _room(63, "livingroom721", 401.5, 0.6808, 2.9130, 2793, 595, EXCLUDED),
    _room(105, "bedroom1114", 215.4, 0.1448, 0.1135, 2652, 617, HOLDOUT),
    _room(242, "livingroom2239", 1082.7, 1.8423, 3.8765, 6755, 674, TRAIN),
    _room(106, "hall1086", 846.5, 0.5848, 1.2987, 3707, 700, HOLDOUT),
    _room(96, "livingroom997", 771.2, 0.5849, 6.1939, 1231, 766, EXCLUDED),
    _room(96, "hall998", 596.7, 0.8123, 6.5235, 1988, 776, TRAIN),
    _room(61, "bathroom698", 692.1, 0.9009, 3.8697, 2890, 777, TRAIN),
    _room(65, "bedroom736", 708.1, 2.1902, 11.0094, 4508, 857, HOLDOUT),
    _room(65, "playroom744", 648.0, 1.6740, 10.8572, 3776, 905, HOLDOUT),
    _room(65, "bedroom743", 1201.9, 3.1505, 22.2977, 5025, 910, HOLDOUT),
    _room(65, "bathroom734", 786.1, 1.5150, 8.4843, 3830, 957, HOLDOUT),
    _room(228, "livingroom2108", 579.3, 0.6848, 5.6462, 2671, 987, EXCLUDED),
    _room(228, "hall2105", 501.4, 0.5641, 7.5268, 2412, 1047, EXCLUDED),
    _room(242, "bedroom2255", 2105.7, 2.1821, 6.4524, 4684, 1049, TRAIN),
    _room(168, "hall1531", 1364.5, 3.2169, 6.8118, 14145, 1058, TRAIN),
    _room(63, "bathroom723", 635.7, 0.9437, 10.9398, 3083, 1118, HOLDOUT),
    _room(145, "bedroom1350", 92.6, 0.0343, 0.0200, 596, 1192, EXCLUDED),
    _room(61, "hall693", 599.1, 1.4765, 7.8391, 5662, 1214, TRAIN),
    _room(225, "hall2079", 1063.9, 0.5069, 3.3819, 2863, 1277, EXCLUDED),
    _room(73, "bedroom786", 586.9, 1.0879, 9.2390, 4442, 1304, TRAIN),
    _room(61, "bedroom700", 539.2, 1.1138, 6.2867, 5741, 1349, TRAIN),
    _room(225, "bedroom2081", 1120.5, 1.6939, 9.1471, 6198, 1411, HOLDOUT),
    _room(225, "bathroom2080", 947.6, 0.2256, 0.4063, 48615, 1425, EXCLUDED),
    _room(63, "bedroom725", 1713.5, 1.3416, 15.0163, 3639, 1436, HOLDOUT),
    _room(105, "bedroom1115", 799.2, 0.8693, 13.5416, 3750, 1481, HOLDOUT),
    _room(212, "kitchen1973", 1177.8, 0.8971, 5.7672, 4327, 1483, HOLDOUT),
    _room(225, "kitchen2086", 1810.0, 1.4361, 31.9199, 3654, 1486, HOLDOUT),
    _room(105, "hall1111", 917.3, 0.6387, 5.6180, 3902, 1529, EXCLUDED),
    _room(73, "bedroom784", 970.2, 1.8606, 18.3162, 7171, 1705, TRAIN),
    _room(73, "hall782", 549.1, 0.8489, 5.2777, 7463, 1862, TRAIN),
    _room(139, "kitchen1315", 1592.6, 0.4665, 5.7390, 3271, 1956, EXCLUDED),
    _room(136, "kitchen1294", 891.9, 0.7277, 8.1481, 5223, 1959, EXCLUDED),
    _room(208, "bedroom1937", 2405.7, 1.1525, 11.1413, 4533, 1990, TRAIN),
    _room(61, "bedroom699", 956.3, 0.6092, 4.8908, 5802, 1999, EXCLUDED),
    _room(136, "bathroom1292", 2777.9, 2.5777, 24.7113, 8679, 2018, TRAIN),
    _room(62, "bedroom708", 2253.1, 1.5163, 11.9305, 7161, 2202, HOLDOUT),
    _room(62, "livingroom706", 988.2, 0.9881, 7.7004, 7546, 2222, HOLDOUT),
    _room(65, "hall731", 1276.5, 1.0468, 13.1957, 6356, 2232, HOLDOUT),
    _room(227, "bedroom2100", 536.8, 0.8663, 6.9415, 9388, 2581, TRAIN),
    _room(208, "utility1939", 4619.2, 4.2485, 21.2868, 20111, 2743, TRAIN),
    _room(146, "kitchen1355", 1738.7, 1.3148, 11.2618, 11124, 3133, TRAIN),
    _room(145, "bedroom1346", 904.4, 0.5398, 6.5365, 10181, 3698, EXCLUDED),
    _room(62, "hall705", 836.9, 0.8139, 9.4245, 11893, 3833, EXCLUDED),
    _room(162, "bathroom1623", 1149.6, 1.4773, 4.8404, 36851, 4570, HOLDOUT),
)

#: The number of strata the split balances.
FIFTHS = 5


def bound_parameters(room: FittedRoom) -> list[str]:
    """Return the parameters whose fitted value sits on a bound of :data:`FIT_BOUNDS`."""
    return [
        name
        for name, (lower, upper) in FIT_BOUNDS.items()
        if getattr(room.plant, name) <= lower * (1.0 + _ON_BOUND_RELATIVE)
        or getattr(room.plant, name) >= upper / (1.0 + _ON_BOUND_RELATIVE)
    ]


def rooms_of(room_set: RoomSet) -> tuple[FittedRoom, ...]:
    """Return the rooms on one side of the split, from the fastest to the slowest."""
    return tuple(room for room in FITTED_ROOMS if room.room_set is room_set)


#: The rooms that run: both sides of the split, from the fastest to the slowest.
SPLIT_ROOMS: tuple[FittedRoom, ...] = tuple(
    room for room in FITTED_ROOMS if room.room_set is not EXCLUDED
)


def t50_fifth(room: FittedRoom) -> int:
    """Return the fifth of the split rooms by ``t50`` that ``room`` is in, 0 fastest.

    Raises
    ------
    ValueError
        If ``room`` is excluded.
    """
    return SPLIT_ROOMS.index(room) * FIFTHS // len(SPLIT_ROOMS)


def _median_room(rooms: list[FittedRoom]) -> FittedRoom:
    """Return the room nearest the rooms' median ``t50``, the faster on a tie."""
    median = statistics.median(room.t50_min for room in rooms)
    return min(rooms, key=lambda room: (abs(room.t50_min - median), room.t50_min))


#: The regression gate's rooms: in each fifth, the training room nearest
#: the fifth's median training ``t50``. The gate never runs a holdout room.
GATE_ROOMS: tuple[FittedRoom, ...] = tuple(
    _median_room([room for room in rooms_of(TRAIN) if t50_fifth(room) == fifth])
    for fifth in range(FIFTHS)
)
