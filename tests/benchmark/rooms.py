"""The rooms fitted to measured homes, their radiators, and the split into training and holdout rooms.

Each row is one radiator-heated room of the IDEAL Household Energy
Dataset: Pullinger, M. et al. (2021), *The IDEAL household energy
dataset, electricity, gas, contextual sensor data and survey data for
255 UK homes*, Scientific Data 8:146; data at Edinburgh DataShare,
doi:10.7488/ds/2836, licensed CC BY 4.0
(https://creativecommons.org/licenses/by/4.0/). The table holds the RC3
room and wall parameters fitted to it and what its radiator's pipe
clamps measured (DESIGN.md §8), not the data.

Each room's radiator follows from its own clamps: the flow temperature,
the share of the flow's excess over the room the radiator keeps at full
flow (:func:`full_flow_share`), and the time constant of its free
cool-down (:func:`radiator_time_constant_min`). The dataset measures no
valve position, so the valve characteristic is drawn: half the rooms get
a linear valve and half an equal-percentage one, shuffled with
:data:`VALVE_SEED`.

All 56 fitted rooms are listed. Four are ``EXCLUDED`` because their fit
ends on a bound of the fit (:data:`FIT_BOUNDS`). The other 52 are split by
home into ``TRAIN`` and ``HOLDOUT`` rooms, stratified by ``t50`` and by
radiator headroom (:func:`headroom`); the split is fixed. DESIGN.md §8
gives the derivation, the rule that picked the split and how the two
sides are used.
"""

from __future__ import annotations

from dataclasses import dataclass
from enum import StrEnum
import random
import statistics

from .actuator import ActuatorParams, ActuatorProfile
from .plant import PlantParams


class RoomSet(StrEnum):
    """The side of the split a room is on, or that it is left out."""

    TRAIN = "train"
    HOLDOUT = "holdout"
    EXCLUDED = "excluded"


TRAIN = RoomSet.TRAIN
HOLDOUT = RoomSet.HOLDOUT
EXCLUDED = RoomSet.EXCLUDED

EQ = ActuatorProfile.EQUAL_PERCENTAGE
LIN = ActuatorProfile.LINEAR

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

#: The largest share of the flow's excess over the room a measured
#: radiator keeps at full flow. Above it the measured supply-return spread
#: is below about 3.5 K at the median supply excess, where a 1 K clamp
#: error moves the heater gain by more than half, so the clamps measure no
#: share there and the room takes the median of the rooms they do measure
#: (:func:`full_flow_share`). A spread that comes out negative, the return
#: warmer than the flow, falls in the same case.
MAX_FULL_FLOW_SHARE = 0.95

#: The fewest free cool-downs a room needs for its own radiator time
#: constant; a room with fewer takes the median of the rooms that have
#: them. A cool-down counts where the clamps' mean excess over the room
#: does not rise by more than :data:`COOL_DOWN_RISE_TOLERANCE_K_PER_MIN`
#: from one minute to the next over the fitted span.
MIN_COOL_DOWNS = 5

#: The rise per minute a free cool-down may show and still count as one:
#: half the clamps' 0.1 K resolution, so a radiator that reheats during
#: the decay is not read as a slow one.
COOL_DOWN_RISE_TOLERANCE_K_PER_MIN = 0.05

#: The seed the valve characteristics are shuffled with.
VALVE_SEED = 20261210

#: The equal-percentage valve's exponent (DESIGN.md §8, *Actuator*).
EQUAL_PERCENTAGE_EXPONENT = 3.0

#: The steady state a room's headroom is taken at: the coldest one the
#: scenarios that run in every room hold, 21 °C at -5 °C outdoor.
HEADROOM_T_ROOM = 21.0
HEADROOM_T_OUTDOOR = -5.0


@dataclass(frozen=True)
class RadiatorClamps:
    """What a room's radiator pipe clamps measured, November to March.

    Attributes
    ----------
    T_supply : float
        The 95th percentile of the flow pipe clamp while it is more than
        20 K above the room, in °C: the flow temperature the boiler
        delivers to this radiator.
    spread_K : float
        The median flow-minus-return difference while the supply is within
        5 K of ``T_supply`` and steady, less the two clamps' difference at
        rest, in K.
    supply_excess_K : float
        The median of the flow clamp's excess over the room in the same
        minutes, in K.
    cool_down_min : float | None
        The median time constant of the clamps' mean falling to the room
        after the supply stops, in minutes; ``None`` where fewer than
        :data:`MIN_COOL_DOWNS` cool-downs were found.
    """

    T_supply: float
    spread_K: float
    supply_excess_K: float
    cool_down_min: float | None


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
        The fitted room and wall with the radiator its clamps give.
    t50_min : float
        Minutes the room needs to move halfway after a step in radiator
        temperature, from the fitted parameters.
    clamps : RadiatorClamps
        What the radiator's pipe clamps measured.
    valve : ActuatorProfile
        The valve characteristic drawn for the room.
    room_set : RoomSet
        The side of the split, or ``EXCLUDED``.
    """

    home: int
    room: str
    plant: PlantParams
    t50_min: float
    clamps: RadiatorClamps
    valve: ActuatorProfile
    room_set: RoomSet

    @property
    def name(self) -> str:
        """Return the room's plant name, ``ideal_<home>_<room>``."""
        return f"ideal_{self.home}_{self.room}"


def measured_full_flow_share(clamps: RadiatorClamps) -> float:
    """Return the share of the flow's excess over the room the clamps measure at full flow.

    The radiator's mean temperature is the mean of its flow and return, so
    it sits half the spread below the flow:
    ``1 - spread / (2 * supply excess)``.
    """
    return 1.0 - clamps.spread_K / (2.0 * clamps.supply_excess_K)


def full_flow_share(clamps: RadiatorClamps) -> float:
    """Return the share of the flow's excess over the room the radiator keeps at full flow.

    The measured share (:func:`measured_full_flow_share`) where it is at
    most :data:`MAX_FULL_FLOW_SHARE`; above it the clamps measure none, and
    the room takes the median of the rooms they do measure.
    """
    share = measured_full_flow_share(clamps)
    if share > MAX_FULL_FLOW_SHARE:
        return MEDIAN_FULL_FLOW_SHARE
    return share


def heater_gain(clamps: RadiatorClamps) -> float:
    """Return the plant's ``gain_heater`` that keeps :func:`full_flow_share` at full flow.

    At full flow the plant's radiator settles at ``g / (1 + g)`` of the
    way from the room to the flow.
    """
    share = full_flow_share(clamps)
    return share / (1.0 - share)


def _measured_cool_downs() -> list[float]:
    return [
        cool_down
        for _home, _room, *_fit, _supply, _spread, _excess, cool_down, _valve, _set in _ROWS
        if cool_down is not None
    ]


def radiator_time_constant_min(clamps: RadiatorClamps) -> float:
    """Return the radiator's time constant: its own cool-down, or the rooms' median."""
    if clamps.cool_down_min is not None:
        return clamps.cool_down_min
    return MEDIAN_COOL_DOWN_MIN


def valve_params(profile: ActuatorProfile) -> ActuatorParams:
    """Return the actuator of a room's valve characteristic."""
    return ActuatorParams(
        profile=profile, equal_percentage_exponent=EQUAL_PERCENTAGE_EXPONENT
    )


def headroom(room: FittedRoom) -> float:
    """Return the radiator's full-flow heat over the heat the room needs at the headroom point.

    Both in the plant's units at :data:`HEADROOM_T_ROOM` and
    :data:`HEADROOM_T_OUTDOOR`, the wall at rest. Below 1 the radiator
    cannot hold that room temperature at that outdoor temperature.
    """
    p = room.plant
    share = p.gain_heater / (1.0 + p.gain_heater)
    delivered = p.coupling_rad_room * share * (p.T_water - HEADROOM_T_ROOM)
    needed = (
        p.r_room_wall / (1.0 + p.r_room_wall) * (HEADROOM_T_ROOM - HEADROOM_T_OUTDOOR)
    )
    return delivered / needed


#: Each row: home, room, τ_r min, c, r, τ_w min, t50 min; the clamps'
#: supply °C, spread K, supply excess K and cool-down min; the valve and
#: the side of the split. From the fastest room to the slowest.
_ROWS: tuple[
    tuple[
        int,
        str,
        float,
        float,
        float,
        float,
        float,
        float,
        float,
        float,
        float | None,
        ActuatorProfile,
        RoomSet,
    ],
    ...,
] = (
    (
        169,
        "hall1550",
        220.7,
        0.5172,
        1.1291,
        1011,
        193,
        51.0,
        16.8,
        32.3,
        None,
        EQ,
        HOLDOUT,
    ),
    (
        175,
        "bedroom1641",
        246.0,
        0.6238,
        1.1887,
        16391,
        202,
        50.6,
        4.3,
        26.9,
        None,
        EQ,
        HOLDOUT,
    ),
    (
        90,
        "bathroom960",
        193.4,
        0.3385,
        0.8907,
        11772,
        223,
        70.2,
        -0.9,
        45.4,
        28.8,
        EQ,
        HOLDOUT,
    ),
    (
        90,
        "bedroom959",
        242.1,
        0.4437,
        1.0430,
        2153,
        236,
        72.0,
        9.8,
        47.6,
        None,
        EQ,
        HOLDOUT,
    ),
    (
        208,
        "bedroom1936",
        192.9,
        0.3925,
        1.6179,
        3608,
        292,
        55.1,
        13.4,
        34.1,
        None,
        LIN,
        HOLDOUT,
    ),
    (
        168,
        "kitchen1534",
        28.1,
        0.0335,
        0.0200,
        1999,
        368,
        42.2,
        4.5,
        21.1,
        None,
        EQ,
        EXCLUDED,
    ),
    (
        106,
        "bedroom1088",
        345.8,
        0.3380,
        0.7555,
        6911,
        389,
        64.7,
        11.5,
        41.3,
        24.9,
        LIN,
        TRAIN,
    ),
    (
        73,
        "bathroom787",
        220.8,
        0.3354,
        0.0200,
        890,
        431,
        59.4,
        -0.5,
        38.2,
        23.3,
        LIN,
        EXCLUDED,
    ),
    (
        242,
        "bathroom2258",
        771.8,
        2.0534,
        6.0322,
        2123,
        436,
        62.3,
        10.0,
        37.0,
        35.2,
        EQ,
        TRAIN,
    ),
    (
        169,
        "bathroom1548",
        569.0,
        0.8241,
        3.3035,
        1130,
        452,
        49.3,
        5.7,
        30.2,
        33.7,
        EQ,
        HOLDOUT,
    ),
    (
        106,
        "bedroom1089",
        940.0,
        1.0730,
        1.2729,
        5742,
        496,
        67.0,
        17.1,
        43.6,
        30.1,
        EQ,
        TRAIN,
    ),
    (
        168,
        "bedroom1538",
        31.7,
        0.0203,
        0.0200,
        4272,
        554,
        43.8,
        0.3,
        23.2,
        27.4,
        LIN,
        EXCLUDED,
    ),
    (
        63,
        "livingroom721",
        401.5,
        0.6808,
        2.9130,
        2793,
        595,
        52.4,
        11.2,
        33.3,
        None,
        LIN,
        TRAIN,
    ),
    (
        105,
        "bedroom1114",
        215.4,
        0.1448,
        0.1135,
        2652,
        617,
        51.1,
        5.6,
        28.6,
        None,
        LIN,
        TRAIN,
    ),
    (
        242,
        "livingroom2239",
        1082.7,
        1.8423,
        3.8765,
        6755,
        674,
        60.0,
        10.2,
        37.1,
        None,
        EQ,
        TRAIN,
    ),
    (
        106,
        "hall1086",
        846.5,
        0.5848,
        1.2987,
        3707,
        700,
        66.3,
        9.5,
        42.8,
        37.4,
        EQ,
        TRAIN,
    ),
    (
        96,
        "livingroom997",
        771.2,
        0.5849,
        6.1939,
        1231,
        766,
        71.5,
        10.0,
        48.9,
        28.4,
        EQ,
        TRAIN,
    ),
    (
        96,
        "hall998",
        596.7,
        0.8123,
        6.5235,
        1988,
        776,
        60.3,
        6.3,
        36.2,
        None,
        LIN,
        TRAIN,
    ),
    (
        61,
        "bathroom698",
        692.1,
        0.9009,
        3.8697,
        2890,
        777,
        68.8,
        11.0,
        47.0,
        35.4,
        EQ,
        TRAIN,
    ),
    (
        65,
        "bedroom736",
        708.1,
        2.1902,
        11.0094,
        4508,
        857,
        56.8,
        4.5,
        33.2,
        None,
        EQ,
        HOLDOUT,
    ),
    (
        65,
        "playroom744",
        648.0,
        1.6740,
        10.8572,
        3776,
        905,
        56.6,
        4.5,
        34.0,
        22.3,
        LIN,
        HOLDOUT,
    ),
    (
        65,
        "bedroom743",
        1201.9,
        3.1505,
        22.2977,
        5025,
        910,
        58.1,
        4.5,
        34.7,
        24.0,
        EQ,
        HOLDOUT,
    ),
    (
        65,
        "bathroom734",
        786.1,
        1.5150,
        8.4843,
        3830,
        957,
        56.3,
        3.2,
        34.7,
        None,
        LIN,
        HOLDOUT,
    ),
    (
        228,
        "livingroom2108",
        579.3,
        0.6848,
        5.6462,
        2671,
        987,
        60.0,
        11.1,
        37.2,
        26.4,
        EQ,
        HOLDOUT,
    ),
    (
        228,
        "hall2105",
        501.4,
        0.5641,
        7.5268,
        2412,
        1047,
        53.8,
        -2.0,
        30.4,
        None,
        LIN,
        HOLDOUT,
    ),
    (
        242,
        "bedroom2255",
        2105.7,
        2.1821,
        6.4524,
        4684,
        1049,
        69.5,
        16.0,
        45.5,
        34.2,
        LIN,
        TRAIN,
    ),
    (
        168,
        "hall1531",
        1364.5,
        3.2169,
        6.8118,
        14145,
        1058,
        52.3,
        12.3,
        27.8,
        None,
        EQ,
        TRAIN,
    ),
    (
        63,
        "bathroom723",
        635.7,
        0.9437,
        10.9398,
        3083,
        1118,
        50.9,
        4.5,
        31.8,
        None,
        LIN,
        TRAIN,
    ),
    (
        145,
        "bedroom1350",
        92.6,
        0.0343,
        0.0200,
        596,
        1192,
        62.5,
        21.9,
        43.9,
        None,
        EQ,
        EXCLUDED,
    ),
    (
        61,
        "hall693",
        599.1,
        1.4765,
        7.8391,
        5662,
        1214,
        68.6,
        33.5,
        44.8,
        22.7,
        LIN,
        TRAIN,
    ),
    (
        225,
        "hall2079",
        1063.9,
        0.5069,
        3.3819,
        2863,
        1277,
        50.5,
        10.8,
        30.5,
        31.8,
        LIN,
        HOLDOUT,
    ),
    (
        73,
        "bedroom786",
        586.9,
        1.0879,
        9.2390,
        4442,
        1304,
        69.0,
        10.1,
        47.5,
        27.4,
        LIN,
        HOLDOUT,
    ),
    (
        61,
        "bedroom700",
        539.2,
        1.1138,
        6.2867,
        5741,
        1349,
        69.9,
        5.6,
        46.8,
        25.7,
        LIN,
        TRAIN,
    ),
    (
        225,
        "bedroom2081",
        1120.5,
        1.6939,
        9.1471,
        6198,
        1411,
        49.4,
        19.2,
        28.8,
        None,
        EQ,
        HOLDOUT,
    ),
    (
        225,
        "bathroom2080",
        947.6,
        0.2256,
        0.4063,
        48615,
        1425,
        48.0,
        18.9,
        28.3,
        32.8,
        LIN,
        HOLDOUT,
    ),
    (
        63,
        "bedroom725",
        1713.5,
        1.3416,
        15.0163,
        3639,
        1436,
        44.0,
        1.5,
        25.5,
        None,
        EQ,
        TRAIN,
    ),
    (
        105,
        "bedroom1115",
        799.2,
        0.8693,
        13.5416,
        3750,
        1481,
        56.8,
        4.5,
        33.2,
        24.4,
        LIN,
        TRAIN,
    ),
    (
        212,
        "kitchen1973",
        1177.8,
        0.8971,
        5.7672,
        4327,
        1483,
        50.0,
        14.0,
        32.9,
        None,
        LIN,
        TRAIN,
    ),
    (
        225,
        "kitchen2086",
        1810.0,
        1.4361,
        31.9199,
        3654,
        1486,
        47.0,
        16.0,
        27.9,
        32.8,
        LIN,
        HOLDOUT,
    ),
    (
        105,
        "hall1111",
        917.3,
        0.6387,
        5.6180,
        3902,
        1529,
        66.1,
        6.8,
        43.2,
        25.9,
        EQ,
        TRAIN,
    ),
    (
        73,
        "bedroom784",
        970.2,
        1.8606,
        18.3162,
        7171,
        1705,
        67.5,
        8.5,
        46.8,
        24.6,
        LIN,
        HOLDOUT,
    ),
    (
        73,
        "hall782",
        549.1,
        0.8489,
        5.2777,
        7463,
        1862,
        68.7,
        3.1,
        45.4,
        23.0,
        EQ,
        HOLDOUT,
    ),
    (
        139,
        "kitchen1315",
        1592.6,
        0.4665,
        5.7390,
        3271,
        1956,
        51.5,
        4.1,
        30.6,
        27.7,
        LIN,
        TRAIN,
    ),
    (
        136,
        "kitchen1294",
        891.9,
        0.7277,
        8.1481,
        5223,
        1959,
        57.2,
        6.3,
        35.0,
        51.1,
        EQ,
        HOLDOUT,
    ),
    (
        208,
        "bedroom1937",
        2405.7,
        1.1525,
        11.1413,
        4533,
        1990,
        58.2,
        21.5,
        38.7,
        None,
        EQ,
        HOLDOUT,
    ),
    (
        61,
        "bedroom699",
        956.3,
        0.6092,
        4.8908,
        5802,
        1999,
        66.8,
        3.8,
        46.9,
        30.3,
        EQ,
        TRAIN,
    ),
    (
        136,
        "bathroom1292",
        2777.9,
        2.5777,
        24.7113,
        8679,
        2018,
        40.6,
        4.5,
        20.4,
        44.7,
        LIN,
        HOLDOUT,
    ),
    (
        62,
        "bedroom708",
        2253.1,
        1.5163,
        11.9305,
        7161,
        2202,
        65.5,
        10.1,
        42.9,
        23.0,
        EQ,
        TRAIN,
    ),
    (
        62,
        "livingroom706",
        988.2,
        0.9881,
        7.7004,
        7546,
        2222,
        59.4,
        11.3,
        36.8,
        24.0,
        EQ,
        TRAIN,
    ),
    (
        65,
        "hall731",
        1276.5,
        1.0468,
        13.1957,
        6356,
        2232,
        64.0,
        10.5,
        43.0,
        None,
        LIN,
        HOLDOUT,
    ),
    (
        227,
        "bedroom2100",
        536.8,
        0.8663,
        6.9415,
        9388,
        2581,
        63.4,
        1.8,
        39.4,
        None,
        EQ,
        TRAIN,
    ),
    (
        208,
        "utility1939",
        4619.2,
        4.2485,
        21.2868,
        20111,
        2743,
        54.0,
        4.0,
        32.0,
        None,
        LIN,
        HOLDOUT,
    ),
    (
        146,
        "kitchen1355",
        1738.7,
        1.3148,
        11.2618,
        11124,
        3133,
        56.3,
        0.5,
        29.4,
        28.5,
        LIN,
        HOLDOUT,
    ),
    (
        145,
        "bedroom1346",
        904.4,
        0.5398,
        6.5365,
        10181,
        3698,
        54.6,
        8.3,
        35.1,
        36.8,
        EQ,
        TRAIN,
    ),
    (
        62,
        "hall705",
        836.9,
        0.8139,
        9.4245,
        11893,
        3833,
        72.3,
        5.3,
        47.9,
        51.8,
        LIN,
        TRAIN,
    ),
    (
        162,
        "bathroom1623",
        1149.6,
        1.4773,
        4.8404,
        36851,
        4570,
        63.0,
        12.7,
        39.8,
        29.5,
        LIN,
        HOLDOUT,
    ),
)

#: The median own cool-down of the rooms that have one, in minutes.
MEDIAN_COOL_DOWN_MIN: float = statistics.median(_measured_cool_downs())

#: The median full-flow share of the rooms whose clamps measure one.
MEDIAN_FULL_FLOW_SHARE: float = statistics.median(
    share
    for share in (
        measured_full_flow_share(
            RadiatorClamps(
                T_supply=supply,
                spread_K=spread,
                supply_excess_K=excess,
                cool_down_min=cool_down,
            )
        )
        for _home, _room, *_fit, supply, spread, excess, cool_down, _valve, _set in _ROWS
    )
    if share <= MAX_FULL_FLOW_SHARE
)


def _room(
    home: int,
    room: str,
    tau_room_min: float,
    coupling_rad_room: float,
    r_room_wall: float,
    tau_wall_min: float,
    t50_min: float,
    T_supply: float,
    spread_K: float,
    supply_excess_K: float,
    cool_down_min: float | None,
    valve: ActuatorProfile,
    room_set: RoomSet,
) -> FittedRoom:
    clamps = RadiatorClamps(
        T_supply=T_supply,
        spread_K=spread_K,
        supply_excess_K=supply_excess_K,
        cool_down_min=cool_down_min,
    )
    return FittedRoom(
        home=home,
        room=room,
        plant=PlantParams(
            tau_room_min=tau_room_min,
            tau_rad_min=radiator_time_constant_min(clamps),
            gain_heater=heater_gain(clamps),
            coupling_rad_room=coupling_rad_room,
            T_water=T_supply,
            tau_wall_min=tau_wall_min,
            r_room_wall=r_room_wall,
        ),
        t50_min=t50_min,
        clamps=clamps,
        valve=valve,
        room_set=room_set,
    )


#: Every fitted room, from the fastest to the slowest.
FITTED_ROOMS: tuple[FittedRoom, ...] = tuple(_room(*row) for row in _ROWS)


def drawn_valves(count: int) -> list[ActuatorProfile]:
    """Return the valve characteristics of ``count`` rooms in table order.

    Half equal-percentage, half linear (the odd one linear), shuffled with
    :data:`VALVE_SEED`.
    """
    valves = [EQ] * (count // 2) + [LIN] * (count - count // 2)
    random.Random(VALVE_SEED).shuffle(valves)
    return valves


#: The number of strata by ``t50`` the split balances.
FIFTHS = 5

#: The number of strata by :func:`headroom` the split balances.
HEADROOM_THIRDS = 3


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


#: The holdout rooms that were training rooms under the split before this
#: one, which held 18 training and 18 holdout rooms of the same homes'
#: fits and excluded 20. A change decided before this split may have been
#: tuned against them, so only the holdout rooms of other homes confirm it
#: (:func:`never_trained_holdout_rooms`, DESIGN.md §8).
TRAINED_BEFORE_THE_SPLIT: frozenset[str] = frozenset(
    {
        "ideal_136_bathroom1292",
        "ideal_146_kitchen1355",
        "ideal_169_bathroom1548",
        "ideal_169_hall1550",
        "ideal_208_bedroom1937",
        "ideal_208_utility1939",
        "ideal_73_bedroom784",
        "ideal_73_bedroom786",
        "ideal_73_hall782",
    }
)


def never_trained_holdout_rooms() -> tuple[FittedRoom, ...]:
    """Return the holdout rooms of homes no split has trained on, fastest first.

    A home whose rooms an earlier split trained on is left out whole: its
    other rooms share its building, boiler and household, so they would
    repeat what the trained ones showed, as the split by home assumes.
    """
    trained_homes = {
        room.home for room in FITTED_ROOMS if room.name in TRAINED_BEFORE_THE_SPLIT
    }
    return tuple(room for room in rooms_of(HOLDOUT) if room.home not in trained_homes)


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


def headroom_third(room: FittedRoom) -> int:
    """Return the third of the split rooms by :func:`headroom` that ``room`` is in, 0 lowest.

    Raises
    ------
    ValueError
        If ``room`` is excluded.
    """
    by_headroom = sorted(SPLIT_ROOMS, key=headroom)
    return by_headroom.index(room) * HEADROOM_THIRDS // len(SPLIT_ROOMS)


def valve_of(plant: PlantParams) -> ActuatorParams | None:
    """Return the valve of the fitted room whose plant ``plant`` is, or ``None``."""
    for room in FITTED_ROOMS:
        if room.plant == plant:
            return valve_params(room.valve)
    return None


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
