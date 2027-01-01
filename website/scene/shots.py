"""The film of the home page: one shot for each chapter.

A shot is a camera that moves in one direction and a room that changes
meanwhile. The left third of the picture stays dark and calm: the text of the
chapter stands there. The camera goes on in the direction of the shot before.
"""

from collections.abc import Callable
from dataclasses import dataclass, replace
import json
import math
from pathlib import Path

from devices import VALVE
from extras import ASIDE, COOLER
from room import CONTACT, HUB, SENSOR, TABLET
from shapes import Point


@dataclass(frozen=True)
class View:
    """Where the camera stands and what it sees."""

    at: Point
    aim: Point
    lens: float
    """The focal length in millimetres on a full frame camera."""
    sharp: Point
    """The place in focus."""
    stop: float
    """The aperture. A small number blurs more."""
    aside: float = 0.17
    """How far the aim stands to the right of the middle, as a share of the width."""


@dataclass(frozen=True)
class State:
    """What the room is like at one moment."""

    lamp: float = 1.0
    """The floor lamp, 1 is its usual light."""
    sky: float = 1.0
    """The light of the evening outside."""
    fill: float = 0.35
    """The soft light from behind the camera."""
    heat: float = 0.0
    """How hot the radiator is."""
    valve_shows: str = "21"
    lit: float = 0.55
    """The share of the bars around the number that are lit."""
    display: float = 1.0
    """How bright the number on the thermostat is."""
    card: str = "heating"
    """What the card on the display in the room shows, see ``display.ts``."""
    sensor_shows: str = "19.0"
    open: float = 1.0
    """How far the valve is open."""
    wing: float = 0.0
    """How far the window is open, in degrees."""
    draught: float = 0.0
    warm_air: float = 0.0
    """How plainly the radiator heats: warm air rises and shimmers over it, and it glows."""
    reach: float = 0.0
    signal: float = 0.0
    flow: float = 0.0
    """How far the hot water has moved, in metres."""
    behind: float = 1.0
    """How hot the water behind the opening is."""
    model: bool = False
    """Shows the room as a cut model on its base. Otherwise the camera is inside."""
    studio: float = 1.0
    """The lamps of the studio around the model."""
    moon: float = 0.0
    garden: float = 0.0
    """More light on the garden, for a view from outside."""
    horizon: float = 1.0
    """How high the painted sky reaches. A low camera sees its end through the window at 1."""
    seen_from_outside: bool = False
    """Closes the open sides of the model, which a view through the window would show."""
    summer: bool = False
    sun: float = 0.0
    rainbow: float = 0.0
    """The light that the crystal in the window throws into the room."""
    thermal: bool = False
    """Shows the picture of a thermal camera."""
    sofa: float = 19.0
    """How warm it is on the sofa. The page shows it beside the picture."""


@dataclass(frozen=True)
class Lamp:
    """A lamp that only one shot has."""

    name: str
    at: Point
    aim: Point
    size: tuple[float, float]
    power: float
    kelvin: float
    mirrored: bool = True
    """Whether shining things show it. Off where a window pane would."""


@dataclass(frozen=True)
class Shot:
    """One chapter of the film."""

    start: View
    end: View
    state: Callable[[float], State]
    cut_open: bool = False
    exposure: float = 0.0
    lamps: tuple[Lamp, ...] = ()
    focus: float = 0.68
    """The middle of the square picture for phones, as a share of the width."""
    extras: tuple[str, ...] = ()
    """Things that only this picture shows, see ``extras.py``."""
    way: Callable[[float], float] = lambda share: share
    """How far the camera has come when a share of the shot has passed."""


def near(place: Point, x: float = 0.0, y: float = 0.0, z: float = 0.0) -> Point:
    """Return a place beside another one.

    Parameters
    ----------
    place : Point
        The other place.
    x : float
        How far to the right.
    y : float
        How far towards the window.
    z : float
        How far up.
    """
    return place[0] + x, place[1] + y, place[2] + z


def step(share: float, start: float, end: float) -> float:
    """Return how far a change has come that runs from one share of the shot to another.

    Parameters
    ----------
    share : float
        The share of the shot that has passed.
    start : float
        When the change starts.
    end : float
        When it is done.
    """
    part = min(1.0, max(0.0, (share - start) / (end - start)))
    return part * part * (3 - 2 * part)


def pulling_back(share: float) -> float:
    """Return the way of a camera that starts close, waits a moment and ends far away.

    It gets faster with its distance. Otherwise it would seem to jump away at once.

    Parameters
    ----------
    share : float
        The share of the shot that has passed.
    """
    farther = 2.3
    return math.expm1(farther * step(share, 0.1, 0.74)) / math.expm1(farther)


STEERING = json.loads(
    (Path(__file__).parents[1] / "src/story/steering.json").read_text()
)
"""How the controller of Better Thermostat warms up a room, see ``steering.py``."""


def steered(what: str, share: float, over: int = 0) -> float:
    """Return what the controller did when a share of the shot has passed.

    Parameters
    ----------
    what : str
        ``room`` is how warm it was, ``valve`` how far it was open in percent.
    share : float
        The share of the shot that has passed.
    over : int
        Takes the mean of so many frames on both sides. The motor moves in steps.
    """
    values = STEERING["better"][what]
    frame = round(share * (len(values) - 1))
    around = values[max(0, frame - over) : frame + over + 1]
    return sum(around) / len(around)


def let_through(share: float) -> float:
    """Return how much water has gone through the valve, as a share of what an open one lets through."""
    steps = round(share * 100)
    return sum(steered("valve", step / 100, 3) for step in range(steps)) / 10000


FACE = near(VALVE, y=-0.13)
CASE = near(VALVE, y=-0.09)


def still(
    at: Point, aim: Point, lens: float, sharp: Point | None = None, stop: float = 5.6
) -> tuple[View, View]:
    """Return the start and the end of a view that does not move. It is sharp where it aims, if nothing else is said."""
    view = View(at, aim, lens, sharp or aim, stop, 0.0)
    return view, view


AT_THE_SENSOR = (
    Lamp(
        "key",
        near(SENSOR, -0.6, 0.55, 0.45),
        near(SENSOR, z=0.03),
        (0.35, 0.5),
        3.4,
        5600,
    ),
    Lamp(
        "edge",
        near(SENSOR, 0.35, -0.22, 0.32),
        near(SENSOR, z=0.05),
        (0.12, 0.35),
        0.9,
        2500,
    ),
    Lamp("cold", (0.2, 2.9, 2.2), (2.6, 1.5, 0.6), (1.2, 1.0), 7, 8200, mirrored=False),
)

AT_THE_VALVE = (
    Lamp(
        "key", near(VALVE, -0.6, -0.2, 0.55), near(VALVE, y=-0.04), (0.45, 0.7), 5, 5200
    ),
    Lamp(
        "edge",
        near(VALVE, 0.35, -0.5, 0.35),
        near(VALVE, y=-0.05),
        (0.2, 0.5),
        3.2,
        2900,
    ),
    Lamp(
        "top", near(VALVE, 0.0, 0.0, 0.7), near(VALVE, y=-0.04), (0.6, 0.25), 2.4, 7000
    ),
)

evening = State()
heating = replace(evening, heat=1.0, warm_air=0.5, valve_shows="23", lit=0.74)

MIDDLE: Point = (0.32, 1.95, 0.42)
"""The middle of the model."""

SHARP: Point = (0.6, 2.0, 0.7)
FROM_THE_FRONT_LEFT = View((-8.6, -13.4, 7.6), MIDDLE, 48.5, SHARP, 0.24, 0.165)

model = replace(evening, model=True)
cosy = replace(
    model, heat=1.3, lamp=1.3, warm_air=0.45, reach=1.0, sensor_shows="21.0", sofa=21.0
)
summer_day = replace(
    model,
    summer=True,
    sun=1.0,
    rainbow=1.0,
    lamp=0.0,
    studio=1.25,
    sky=3.0,
    open=0.0,
    lit=0.0,
    card="summer",
    sofa=24.0,
)

shots: dict[str, Shot] = {
    "start": Shot(
        FROM_THE_FRONT_LEFT,
        View((-6.4, -14.2, 6.0), MIDDLE, 49, SHARP, 0.24, 0.165),
        lambda t: cosy,
        exposure=1.1,
        focus=0.72,
    ),
    "hot-spot": Shot(
        View(
            near(FACE, -0.32, -0.36, 0.16), near(CASE, 0.02, 0.0, 0.02), 80, FACE, 5.6
        ),
        View(
            near(FACE, -0.17, -0.42, 0.07), near(CASE, 0.02, 0.0, 0.01), 85, FACE, 5.6
        ),
        lambda t: replace(
            heating,
            lit=0.60 + 0.14 * step(t, 0.1, 0.6),
            valve_shows="22" if t < 0.4 else "23",
            heat=0.6 + 0.4 * t,
            lamp=0.5,
        ),
        lamps=(
            Lamp("key", near(VALVE, -0.8, -0.45, 0.5), CASE, (0.45, 0.8), 5.5, 5600),
            Lamp("edge", near(VALVE, 0.45, -0.3, 0.5), CASE, (0.2, 0.6), 5.0, 2600),
        ),
    ),
    "valve-shuts": Shot(
        View(
            near(VALVE, -0.13, -0.27, 0.27),
            near(VALVE, 0.0, -0.022),
            68,
            near(VALVE, y=-0.01),
            9.0,
            0.17,
        ),
        View(
            near(VALVE, -0.08, -0.20, 0.23),
            near(VALVE, 0.004, -0.015),
            80,
            near(VALVE, y=-0.005),
            9.0,
            0.17,
        ),
        lambda t: replace(
            heating,
            warm_air=0.0,
            lamp=0.4,
            open=1 - step(t, 0.3, 0.62),
            flow=0.09 * (t - max(0.0, t - 0.55)),
            behind=1 - step(t, 0.52, 0.78),
        ),
        cut_open=True,
        lamps=AT_THE_VALVE,
    ),
    "brands": Shot(
        View(near(HUB, -0.36, -0.86, 0.42), near(HUB, z=0.03), 66, HUB, 4.0, 0.19),
        View((-4.2, -7.9, 4.1), (0.85, 2.45, 0.62), 38, (1.2, 2.8, 0.6), 0.6, 0.12),
        lambda t: replace(
            cosy,
            heat=step(t, 0.85, 1.0),
            warm_air=0.45 * step(t, 0.82, 1.0),
            signal=step(t, 0.46, 0.9),
            sensor_shows="19.0",
            sofa=19.0,
        ),
        exposure=1.00,
        focus=0.72,
        way=pulling_back,
    ),
    "learns": Shot(
        View((0.0, -0.35, 0.97), (2.35, 1.5, 0.62), 36, (2.35, 1.5, 0.6), 2.0, 0.14),
        View((0.8, -1.7, 1.05), (0.95, 3.5, 0.97), 24.5, (2.2, 1.6, 0.6), 2.8, 0.11),
        lambda t: replace(
            heating,
            heat=1.0 - 0.7 * step(t, 0.6, 0.85),
            fill=1.2,
            warm_air=0.6 * (1 - step(t, 0.6, 0.85)),
            reach=step(t, 0.0, 0.6),
            card="heating" if t < 0.6 else "idle",
            sensor_shows="21.0",
            sofa=19 + 2 * step(t, 0.05, 0.6),
        ),
        exposure=0.8,
    ),
    "steers": Shot(
        View(
            near(VALVE, 0.07, -0.22, 0.25),
            near(VALVE, 0.006, -0.034),
            66,
            near(VALVE, y=-0.01),
            9.0,
            0.15,
        ),
        View(
            near(VALVE, 0.02, -0.17, 0.23),
            near(VALVE, 0.008, -0.028),
            82,
            near(VALVE, y=-0.006),
            9.0,
            0.15,
        ),
        lambda t: replace(
            heating,
            warm_air=0.0,
            lamp=0.4,
            open=steered("valve", t, 3) / 100,
            flow=0.16 * let_through(t),
            sofa=steered("room", t),
        ),
        cut_open=True,
        lamps=AT_THE_VALVE,
    ),
    "winter": Shot(
        View((2.5, 8.3, 1.9), (-0.25, 3.95, 1.18), 38, (-0.42, 4.32, 0.35), 1.1, 0.13),
        View((1.6, 7.8, 1.45), (-0.25, 3.95, 1.12), 38, (-0.42, 4.32, 0.35), 1.1, 0.13),
        lambda t: replace(
            cosy,
            seen_from_outside=True,
            sky=0.04,
            studio=0.02,
            garden=0.12,
            warm_air=0.0,
        ),
        exposure=0.8,
        lamps=(
            Lamp("inside", (0.3, 1.2, 2.5), (-0.4, -2.6, 1.1), (1.6, 1.2), 260, 2900),
            Lamp("curtains", (0.0, 2.4, 1.9), (0.0, 3.5, 1.6), (1.4, 0.4), 26, 2900),
        ),
    ),
    "summer": Shot(
        View((-10.8, -11.6, 7.4), MIDDLE, 47, SHARP, 0.24, 0.165),
        View((-4.9, -7.7, 4.3), (0.75, 2.4, 0.66), 37, (1.6, 2.4, 0.8), 0.6, 0.13),
        lambda t: summer_day,
        exposure=1.10,
        focus=0.72,
    ),
    "airing": Shot(
        View((-1.05, 1.5, 1.46), (0.05, 3.5, 1.4), 37, (-0.1, 3.5, 1.6), 2.8),
        View((-0.95, 1.8, 1.44), (0.05, 3.5, 1.38), 37, (-0.1, 3.5, 1.6), 2.8),
        lambda t: replace(
            evening,
            lamp=0.6,
            sky=1.7,
            wing=62 * step(t, 0.1, 0.55),
            draught=step(t, 0.25, 0.6),
            valve_shows="–",
            lit=0.0,
            open=0,
            card="airing" if t > 0.4 else "idle",
            sofa=21 - 0.4 * step(t, 0.4, 1.0),
        ),
        exposure=0.4,
    ),
    "away": Shot(
        View((-6.6, -12.4, 6.0), MIDDLE, 49, SHARP, 0.24, 0.165),
        View((-8.0, -14.4, 7.6), MIDDLE, 49, SHARP, 0.24, 0.165),
        lambda t: replace(
            cosy,
            lamp=1.0 - step(t, 0.12, 0.42),
            heat=0.4 - 0.3 * step(t, 0.3, 0.6),
            studio=0.9 - 0.62 * step(t, 0.12, 0.5),
            display=0.3,
            warm_air=0.0,
            card="idle" if t < 0.3 else "away",
            sofa=21 - 5 * step(t, 0.3, 0.75),
        ),
        exposure=1.1,
        focus=0.72,
    ),
    "boost": Shot(
        View((-3.3, -5.2, 2.7), (0.75, 2.9, 0.55), 36, (0.3, 3.2, 0.5), 0.8, 0.12),
        View((-2.5, -4.4, 2.1), (0.75, 2.9, 0.6), 36, (0.3, 3.2, 0.5), 0.8, 0.12),
        lambda t: replace(
            cosy,
            studio=0.5,
            horizon=1.4,
            lamp=0.9,
            heat=1.0 + 2.4 * step(t, 0.0, 0.45),
            warm_air=0.35 + 0.65 * step(t, 0.1, 0.7),
            reach=0.25 + 0.75 * step(t, 0.1, 0.8),
            card="boost",
            sofa=18 + 6 * step(t, 0.05, 0.75),
        ),
        exposure=0.85,
    ),
    "night": Shot(
        View(
            near(FACE, -0.34, -0.50, 0.03),
            near(CASE, 0.02, 0.0, 0.03),
            62,
            FACE,
            3.2,
            0.15,
        ),
        View((-1.75, 0.35, 1.02), (-0.28, 3.4, 1.12), 35, FACE, 2.8, 0.13),
        lambda t: replace(
            evening,
            lamp=0.0,
            sky=1.0,
            fill=0.5,
            valve_shows="18",
            lit=0.36,
            display=0.35,
            card="sleep",
            sensor_shows="18.0",
            sofa=18.0,
        ),
        exposure=0.5,
        lamps=(
            Lamp(
                "moon",
                near(VALVE, -0.9, -0.6, 1.0),
                CASE,
                (0.6, 0.6),
                5.0,
                11000,
                mirrored=False,
            ),
            Lamp(
                "edge",
                near(VALVE, 0.5, -0.2, 0.8),
                CASE,
                (0.3, 0.5),
                3.0,
                9500,
                mirrored=False,
            ),
        ),
    ),
    "faults": Shot(
        View((-6.4, -11.2, 5.6), (0.35, 2.2, 0.7), 41, SHARP, 0.5, 0.15),
        View((-4.9, -11.4, 4.7), (0.3, 2.35, 0.75), 45, SHARP, 0.5, 0.15),
        lambda t: replace(cosy, thermal=True, sofa=20.0),
        focus=0.72,
    ),
    "saves": Shot(
        View((-2.6, -6.4, 14.0), (0.3, 1.5, 0.0), 42, (0.3, 1.5, 0.3), 0.4, 0.165),
        View((-0.6, -2.6, 16.4), (0.3, 1.7, 0.0), 45, (0.3, 1.7, 0.3), 0.4, 0.165),
        lambda t: replace(cosy, heat=0.3, warm_air=0.0, card="idle", sofa=21.0),
        exposure=1.00,
        focus=0.72,
    ),
    "free": Shot(
        View((-6.4, -14.2, 6.0), MIDDLE, 49, SHARP, 0.24, 0.165),
        FROM_THE_FRONT_LEFT,
        lambda t: cosy,
        exposure=1.1,
        focus=0.72,
    ),
}

STATES: dict[str, State] = {
    "cold": replace(cosy, heat=0.3, warm_air=0.0, card="idle"),
    "warm": cosy,
    "boost": replace(cosy, heat=3.4, warm_air=1.0, card="boost"),
    "away": replace(model, lamp=0.0, heat=0.1, studio=0.3, sky=0.8, card="away"),
    "sleep": replace(
        model, lamp=0.0, heat=0.4, studio=0.0, moon=1.6, sky=1.0, card="sleep"
    ),
    "airing": replace(
        cosy, heat=0.3, warm_air=0.0, wing=70, draught=1.0, card="airing"
    ),
    "summer": summer_day,
}
"""What the model at the top of the page can show. The visitor switches between them. Only somebody who leaves or goes to bed turns the lamp off."""

READABLE = {"de": ("hub",)}
"""The details in which a visitor can read the display, for every other language."""

DETAILS: dict[str, Shot] = {
    "hub": Shot(
        View(
            near(HUB, 0.10, -0.62, 0.34),
            near(HUB, -0.15, 0.02, 0.055),
            50,
            near(HUB, y=-0.02, z=0.04),
            14,
            0.0,
        ),
        View(
            near(HUB, 0.10, -0.62, 0.34),
            near(HUB, -0.15, 0.02, 0.055),
            50,
            near(HUB, y=-0.02, z=0.04),
            14,
            0.0,
        ),
        lambda t: replace(evening, lamp=0.8, fill=1.2),
        exposure=0.5,
        lamps=(
            Lamp(
                "key",
                near(HUB, -0.9, -0.7, 0.9),
                near(HUB, z=0.03),
                (0.6, 0.7),
                20,
                6200,
                mirrored=False,
            ),
        ),
    ),
    "valve": Shot(
        View(
            near(FACE, -0.26, -0.36, 0.10),
            near(CASE, 0.0, 0.02, 0.0),
            62,
            FACE,
            5.6,
            0.0,
        ),
        View(
            near(FACE, -0.26, -0.36, 0.10),
            near(CASE, 0.0, 0.02, 0.0),
            62,
            FACE,
            5.6,
            0.0,
        ),
        lambda t: replace(evening, heat=0.6, lamp=0.5),
        lamps=(
            Lamp("key", near(VALVE, -0.8, -0.45, 0.5), CASE, (0.45, 0.8), 5.5, 5600),
            Lamp("edge", near(VALVE, 0.45, -0.3, 0.5), CASE, (0.2, 0.6), 5.0, 2600),
        ),
    ),
    "sensor": Shot(
        View(
            near(SENSOR, -0.22, 0.42, 0.11),
            near(SENSOR, 0.0, 0.0, 0.035),
            72,
            near(SENSOR, y=0.007, z=0.03),
            2.8,
            0.0,
        ),
        View(
            near(SENSOR, -0.22, 0.42, 0.11),
            near(SENSOR, 0.0, 0.0, 0.035),
            72,
            near(SENSOR, y=0.007, z=0.03),
            2.8,
            0.0,
        ),
        lambda t: replace(evening, lamp=0.14, fill=0.3),
        lamps=AT_THE_SENSOR,
    ),
    "window": Shot(
        *still(near(CONTACT, -0.2, -0.52, 0.06), near(CONTACT, 0.07, 0, -0.012), 46),
        lambda t: replace(evening, lamp=0.8, sky=1.6, wing=16, draught=0.3),
        exposure=0.6,
        lamps=(
            Lamp(
                "key",
                near(CONTACT, -0.7, -0.6, 0.5),
                CONTACT,
                (0.4, 0.6),
                3.0,
                5600,
                mirrored=False,
            ),
        ),
    ),
    "several": Shot(
        *still((-2.9, 2.3, 0.96), (-1.86, 3.36, 0.62), 32, near(FACE, ASIDE), 4.0),
        lambda t: replace(evening, heat=1.3, warm_air=0.3, lamp=1.3, fill=1.0),
        exposure=0.5,
        extras=("second radiator",),
        lamps=(
            Lamp(
                "key",
                near(VALVE, ASIDE - 0.4, -0.7, 0.6),
                near(CASE, ASIDE),
                (0.45, 0.8),
                4,
                5600,
            ),
        ),
    ),
    "cools": Shot(
        *still((0.75, 0.95, 1.62), near(COOLER, 0.0, -0.1, -0.28), 40),
        lambda t: replace(evening, heat=0.0, lamp=0.9, fill=1.6),
        exposure=0.5,
        extras=("air conditioner",),
        lamps=(
            Lamp(
                "key",
                near(COOLER, -1.3, -1.4, 0.3),
                COOLER,
                (0.8, 0.8),
                26,
                7200,
                mirrored=False,
            ),
        ),
    ),
    "degraded": Shot(
        *still(
            near(SENSOR, -0.24, 0.40, 0.10),
            near(SENSOR, 0.0, 0.0, 0.035),
            88,
            near(SENSOR, y=0.007, z=0.03),
            2.8,
        ),
        lambda t: replace(evening, lamp=0.14, fill=0.3, sensor_shows="empty"),
        extras=("empty battery",),
        lamps=AT_THE_SENSOR,
    ),
    "cared-for": Shot(
        *still(
            near(VALVE, -0.05, -0.16, 0.10),
            near(VALVE, 0.006, -0.02, -0.002),
            72,
            near(VALVE, y=-0.014),
            9.0,
        ),
        lambda t: replace(evening, heat=0.6, lamp=0.4, open=0.45, flow=0.05),
        cut_open=True,
        lamps=AT_THE_VALVE,
    ),
    "locked": Shot(
        *still(near(FACE, 0.12, -0.34, 0.09), near(CASE, 0.0, 0.0, 0.0), 66, FACE),
        lambda t: replace(evening, heat=0.6, lamp=0.5, valve_shows="lock", lit=0.55),
        extras=("lock",),
        lamps=(
            Lamp("key", near(VALVE, -0.8, -0.45, 0.5), CASE, (0.45, 0.8), 5.5, 5600),
            Lamp("edge", near(VALVE, 0.45, -0.3, 0.5), CASE, (0.2, 0.6), 5.0, 2600),
        ),
    ),
    "scheduled": Shot(
        *still(
            near(TABLET, -0.2, -0.68, 0.2), near(TABLET, -0.085, 0, 0.088), 50, stop=11
        ),
        lambda t: replace(evening, lamp=0.5, fill=1.0),
        exposure=0.5,
        extras=("clock",),
        lamps=(
            Lamp(
                "key",
                near(TABLET, -1.0, -0.6, 0.7),
                near(TABLET, -0.1, 0, 0.05),
                (0.6, 0.7),
                11,
                6200,
                mirrored=False,
            ),
        ),
    ),
}
"""Single pictures of what a visitor needs and of more functions. Each is one view that does not move."""

PINS: dict[str, Point] = {
    "valve": near(CASE, z=0.027),
    "plate": near(VALVE, y=-0.002),
    "sofa": (2.35, 1.95, 0.62),
    "sensor": near(SENSOR, z=0.056),
    "hub": near(HUB, -0.045, -0.1, 0.005),
    "contact": near(CONTACT, y=-0.02, z=0.05),
    "window": (0.03, 3.42, 1.45),
    "outside": (-0.42, 4.32, 0.62),
    "leak": (0.62, 3.42, 1.0),
    "radiator": (-0.1, 3.36, 0.74),
    "table": (-1.75, -0.05, 0.8),
}
"""The places that a label of the page can point at."""
