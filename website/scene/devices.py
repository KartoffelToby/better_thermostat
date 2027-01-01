"""The devices the story is about, in their real size.

None of them copies a product: they look like what stands in the shops, and
carry no name.
"""

from collections.abc import Sequence
from dataclasses import dataclass
import math
from pathlib import Path
import random

import bpy
from materials import brightness_of, css, picture, plain, shining, splitting_glass
from mathutils import Matrix
from shapes import (
    Point,
    block,
    copies,
    grid,
    knurled,
    moved,
    settled,
    tube,
    turned,
    without,
    words,
)

VALVE: Point = (-0.765, 3.425, 0.69)
"""The middle of the opening that the valve shuts. Its axis points into the room."""

RADIATOR = (-0.7, 0.5)
"""Where the radiator starts and ends."""

RADIATOR_HEIGHT = (0.13, 0.73)
RADIATOR_DEPTH = (3.355, 3.455)

LIFT = 0.0045
"""How far the plate stands away from the opening when the valve is open."""

LEDS = 36
FACING_THE_ROOM = Matrix.Rotation(math.radians(90), 4, "X")

FONT = str(
    Path(bpy.utils.resource_path("LOCAL")) / "datafiles" / "fonts" / "Inter.woff2"
)


def _along(distance: float, aside: float = 0.0, above: float = 0.0) -> Point:
    """Return a place on the axis of the valve, seen from the opening towards the room."""
    return VALVE[0] + aside, VALVE[1] - distance, VALVE[2] + above


def radiator(lacquer: bpy.types.Material) -> None:
    """Build a panel radiator with its grille.

    Parameters
    ----------
    lacquer : bpy.types.Material
        Its paint.
    """
    (left, right), (low, high), (front, back) = (
        RADIATOR,
        RADIATOR_HEIGHT,
        RADIATOR_DEPTH,
    )
    pitch, deep, edge = 0.0333, 0.0045, 0.03

    def ridge(x: float) -> float:
        share = ((x - left - 0.017) / pitch) % 1.0
        away = abs(share - 0.5) * 2
        return min(1.0, max(0.0, (away - 0.62) / 0.2))

    def panel(outwards: float) -> object:
        def place(u: float, v: float) -> Point:
            x = left + (right - left) * u
            v = 0.5 - 0.5 * math.cos(math.pi * v)
            z = low + (high - low) * v
            to_edge = min(z - low, high - z, x - left, right - x)
            fade = min(1.0, max(0.0, (min(z - low, high - z) - edge * 0.5) / edge))
            fade = fade * fade * (3 - 2 * fade)
            rounding = 0.006 * (1 - math.sqrt(1 - (1 - min(1.0, to_edge / 0.006)) ** 2))
            depth = ridge(x) * deep * fade + rounding
            return x, (front + depth) if outwards < 0 else (back - depth), z

        return place

    grid("radiator front", (900, 90), panel(-1), lacquer)
    grid("radiator back", (300, 40), panel(1), lacquer)
    grid(
        "radiator inner front",
        (2, 2),
        lambda u, v: (left + (right - left) * u, front + 0.014, low + (high - low) * v),
        lacquer,
    )
    grid(
        "radiator inner back",
        (2, 2),
        lambda u, v: (left + (right - left) * u, back - 0.014, low + (high - low) * v),
        lacquer,
    )
    middle = (front + back) / 2
    for x in (left + 0.0008, right - 0.0008):
        block(
            "radiator side",
            (0.0016, back - front - 0.012, high - low - 0.03),
            (x, middle, (low + high) / 2),
            lacquer,
            0.0006,
        )
    top = high - 0.004
    for y in (front + 0.0085, middle - 0.014, middle + 0.014, back - 0.0085):
        block(
            "grille bar",
            (right - left - 0.004, 0.0045, 0.002),
            ((left + right) / 2, y, top),
            lacquer,
            0.0006,
        )
    slat = block(
        "grille slat",
        (0.0035, back - front - 0.016, 0.0018),
        (left + 0.012, middle, top),
        lacquer,
        0.0005,
        2,
    )
    count = int((right - left - 0.024) / 0.0095)
    copies(slat, [(0.0095 * index, 0, 0) for index in range(1, count + 1)])
    fin = block(
        "fin",
        (0.0006, back - front - 0.034, high - low - 0.12),
        (left + 0.03, middle, (low + high) / 2),
        lacquer,
        0,
    )
    copies(
        fin,
        [
            (0.0125 * index, 0, 0)
            for index in range(1, int((right - left - 0.06) / 0.0125))
        ],
    )
    for x in (left + 0.16, right - 0.16):
        block(
            "bracket",
            (0.03, 3.5 - back + 0.01, 0.2),
            (x, (3.5 + back) / 2, 0.5),
            lacquer,
            0.002,
        )


@dataclass(frozen=True)
class Metals:
    """The metals of the valve."""

    nickel: bpy.types.Material
    brass: bpy.types.Material
    steel: bpy.types.Material


def metals() -> Metals:
    """Return the metals of the valve."""
    return Metals(
        plain("nickel", "#cfc9be", 0.2, metal=1, grain=0.00002, grain_size=2200),
        plain("brass", "#e0ab4c", 0.3, metal=1, grain=0.00002, grain_size=1500),
        plain("steel", "#d5d6d8", 0.17, metal=1),
    )


def _tool(material: bpy.types.Material) -> bpy.types.Object:
    """Return the block that takes away all above the axis of the valve.

    It starts a hair below the axis: a cut exactly through the corners of a
    turned part leaves the block itself behind.
    """
    hair = 0.00004
    return block(
        "tool",
        (0.6, 0.6, 0.3),
        (VALVE[0], VALVE[1] - 0.05, VALVE[2] + 0.15 - hair),
        material,
        0,
    )


def valve(metal: Metals, cut_open: bool) -> None:
    """Build the valve between the pipe in the wall and the radiator.

    Parameters
    ----------
    metal : Metals
        What it is made of.
    cut_open : bool
        Whether its upper half is taken away.
    """
    to_the_side = RADIATOR[0] - VALVE[0]
    body = turned(
        "valve body",
        [
            (-0.05, 0),
            (-0.05, 0.0128),
            (-0.024, 0.0128),
            (-0.021, 0.0155),
            (0.022, 0.0155),
            (0.025, 0.0125),
            (0.04, 0.0125),
            (0.04, 0),
        ],
        VALVE,
        "-y",
        metal.nickel,
        0.0012,
    )
    joint = turned(
        "valve joint",
        [(0, 0), (0, 0.0115), (0.031, 0.0115), (0.031, 0)],
        _along(0.01),
        "x",
        metal.nickel,
        0.0008,
    )
    nut = turned(
        "valve nut",
        [
            (0.029, 0),
            (0.029, 0.0155),
            (to_the_side + 0.002, 0.0155),
            (to_the_side + 0.002, 0),
        ],
        _along(0.01),
        "x",
        metal.nickel,
        0.0012,
        6,
    )
    nut.data.shade_flat()
    ring = turned(
        "union nut",
        [
            (0.036, 0),
            (0.036, 0.0148),
            (0.0375, 0.0165),
            (0.0505, 0.0165),
            (0.052, 0.0148),
            (0.052, 0),
        ],
        VALVE,
        "-y",
        metal.nickel,
        0.0004,
        720,
    )
    knurled(ring, VALVE, "-y", 90, 0.0006, 0.0160)
    parts = [body, joint, nut, ring]
    if cut_open:
        parts = [_opened(part, metal.brass) for part in parts]
    turned(
        "rosette",
        [(0, 0), (0, 0.03), (0.004, 0.029), (0.009, 0.0165), (0.009, 0)],
        (VALVE[0], 3.5, VALVE[2]),
        "-y",
        metal.nickel,
        0.002,
    )


def _opened(part: bpy.types.Object, inside: bpy.types.Material) -> bpy.types.Object:
    """Drill the way of the water into a part of the valve and take its upper half away."""
    ways = [
        turned(
            "drill",
            [
                (-0.09, 0),
                (-0.09, 0.0085),
                (-0.003, 0.0085),
                (-0.002, 0.0062),
                (0.0, 0.0062),
                (0.0, 0.0112),
                (0.021, 0.0112),
                (0.021, 0.0016),
                (0.08, 0.0016),
                (0.08, 0),
            ],
            VALVE,
            "-y",
            inside,
            0,
        ),
        turned(
            "drill",
            [(0.0, 0), (0.0, 0.0078), (0.1, 0.0078), (0.1, 0)],
            _along(0.0105),
            "x",
            inside,
            0,
        ),
    ]
    for way in ways:
        part = without(part, way)
    return without(part, _tool(inside))


def water() -> tuple[bpy.types.Object, bpy.types.Object]:
    """Return the hot water before the opening and the water behind it, cut like the valve."""
    before = turned(
        "water before",
        [
            (-0.075, 0),
            (-0.075, 0.0084),
            (-0.003, 0.0084),
            (-0.002, 0.0061),
            (0, 0.0061),
            (0, 0),
        ],
        VALVE,
        "-y",
        _flow("water before"),
        0,
    )
    behind = turned(
        "water behind",
        [(0.0001, 0), (0.0001, 0.0111), (0.0209, 0.0111), (0.0209, 0)],
        VALVE,
        "-y",
        _flow("water behind"),
        0,
    )
    beside = turned(
        "water beside",
        [(0.0, 0), (0.0, 0.0077), (0.09, 0.0077), (0.09, 0)],
        _along(0.0105),
        "x",
        behind.data.materials[0],
        0,
    )
    joined = behind.modifiers.new("joined", "BOOLEAN")
    joined.operation, joined.solver, joined.object = "UNION", "EXACT", beside
    behind = settled(behind)
    bpy.data.objects.remove(beside)
    halves = []
    for part in (before, behind):
        tool = _tool(part.data.materials[0])
        tool.location.z -= 0.0012
        halves.append(without(part, tool))
    return halves[0], halves[1]


def _flow(name: str) -> bpy.types.Material:
    """Return water like the coloured resin of a cut model. The film cools it at the node ``heat``."""
    material = plain(name, "#0b0503", 0.035, coat=1.0)
    tree = material.node_tree
    nodes, links = tree.nodes, tree.links
    surface = nodes["Principled BSDF"]
    depth = nodes.new("ShaderNodeLayerWeight")
    depth.inputs["Blend"].default_value = 0.35
    cloudy = nodes.new("ShaderNodeTexNoise")
    cloudy.inputs["Scale"].default_value = 70
    cloudy.inputs["Detail"].default_value = 1
    links.new(
        nodes.new("ShaderNodeTexCoord").outputs["Object"], cloudy.inputs["Vector"]
    )
    light = nodes.new("ShaderNodeMapRange")
    light.inputs["From Min"].default_value, light.inputs["From Max"].default_value = (
        0.3,
        0.75,
    )
    light.inputs["To Min"].default_value, light.inputs["To Max"].default_value = (
        0.42,
        0.95,
    )
    links.new(cloudy.outputs["Fac"], light.inputs["Value"])
    links.new(light.outputs["Result"], surface.inputs["Emission Strength"])
    links.new(heat_of(material).outputs["Result"], surface.inputs["Emission Color"])
    return material


def heat_of(material: bpy.types.Material) -> bpy.types.ShaderNode:
    """Return the node that colours water between cold (0) and hot (1).

    Parameters
    ----------
    material : bpy.types.Material
        The material of the water or of the bubbles in it.
    """
    nodes = material.node_tree.nodes
    heat = nodes.get("heat")
    if heat is None:
        heat = nodes.new("ShaderNodeMix")
        heat.name, heat.data_type = "heat", "RGBA"
        heat.inputs["Factor"].default_value = 1.0
        heat.inputs["A"].default_value = (*css("#123a52"), 1)
        heat.inputs["B"].default_value = (*css("#ff4a08"), 1)
    return heat


BUBBLES = 64


def bubbles() -> None:
    """Put bubbles into the water, which show whether it moves."""
    chance = random.Random(6)
    light = shining("bubble", "#ffb27a", 1.5)
    shape = turned(
        "bubble",
        [
            (-math.cos(math.pi * step / 10), math.sin(math.pi * step / 10))
            for step in range(11)
        ],
        (0, 0, 0),
        "z",
        light,
        0,
        20,
    )
    shape.scale = (0.0,) * 3
    for index in range(BUBBLES):
        ball = bpy.data.objects.new(f"bubble {index:02}", shape.data)
        size = chance.uniform(0.00012, 0.00042)
        ball.scale = (size * 1.5, size, size * 0.7)
        bpy.context.scene.collection.objects.link(ball)


def move_bubbles(way: float) -> None:
    """Carry the bubbles from the wall through the opening to the radiator.

    Parameters
    ----------
    way : float
        How far the water has moved, in metres.
    """
    before, after = 0.075, 0.075
    for index in range(BUBBLES):
        chance = random.Random(index)
        place = (
            chance.random() * (before + after) + way * chance.uniform(0.8, 1.2)
        ) % (before + after)
        aside = chance.uniform(-1, 1)
        up = -0.0011
        if place < before:
            wide = 0.0068 if place < before - 0.006 else 0.0045
            at = _along(place - before, aside * wide, up)
        else:
            gone = place - before
            at = (VALVE[0] + gone, VALVE[1] - 0.0105 + aside * 0.0062, VALVE[2] + up)
        bpy.data.objects[f"bubble {index:02}"].location = at


def closing_part(metal: Metals) -> bpy.types.Object:
    """Return what the motor pushes, as children of one empty that the film moves along the axis.

    Parameters
    ----------
    metal : Metals
        The metals of the valve.
    """
    rubber = plain("rubber", "#0b0b0c", 0.5)
    white = plain("plunger", "#efeeea", 0.3, soft=0.0008)
    carrier = bpy.data.objects.new("closing part", None)
    bpy.context.scene.collection.objects.link(carrier)
    parts = [
        turned(
            "plate",
            [(0, 0), (0, 0.0076), (0.0026, 0.0084), (0.0034, 0.0084), (0.0034, 0)],
            VALVE,
            "-y",
            rubber,
            0.0005,
        ),
        turned(
            "holder",
            [
                (0.0034, 0),
                (0.0034, 0.0066),
                (0.0056, 0.0066),
                (0.007, 0.0032),
                (0.011, 0.0032),
                (0.011, 0),
            ],
            VALVE,
            "-y",
            metal.brass,
            0.0004,
        ),
        turned(
            "pin",
            [(0.0, 0), (0.0, 0.0014), (0.0545, 0.0014), (0.0545, 0)],
            VALVE,
            "-y",
            metal.steel,
            0.0004,
            48,
        ),
        turned(
            "plunger",
            [
                (0.0545, 0),
                (0.0545, 0.0065),
                (0.0565, 0.0075),
                (0.0665, 0.0075),
                (0.0675, 0.0055),
                (0.071, 0.0055),
                (0.071, 0),
            ],
            VALVE,
            "-y",
            white,
            0.0006,
        ),
        turned(
            "thread",
            [(0.071, 0), (0.071, 0.0034), (0.094, 0.0034), (0.094, 0)],
            VALVE,
            "-y",
            metal.steel,
            0.0003,
            64,
        ),
        _spring(metal.steel),
    ]
    for part in parts:
        part.parent = carrier
    return carrier


def _spring(steel: bpy.types.Material) -> bpy.types.Object:
    turns, start, end = 5.5, 0.0112, 0.0205
    points = []
    for step in range(200):
        share = step / 199
        turn = 2 * math.pi * turns * share
        points.append(
            _along(
                start + (end - start) * share,
                0.0052 * math.cos(turn),
                0.0052 * math.sin(turn),
            )
        )
    return tube("spring", points, 0.00045, steel, sides=4)


@dataclass(frozen=True)
class Face:
    """The end of the thermostat that looks into the room."""

    glow: bpy.types.Material
    leds: list[bpy.types.Material]


def thermostat(metal: Metals, cut_open: bool) -> None:
    """Build the thermostat that sits on the valve.

    Parameters
    ----------
    metal : Metals
        The metals of the valve.
    cut_open : bool
        Whether the upper half of its case is taken away.
    """
    white = plain(
        "white plastic", "#ecebe6", 0.34, grain=0.000012, grain_size=5200, soft=0.0012
    )
    cut = plain("cut plastic", "#d9d6cd", 0.55, grain=0.00002, grain_size=2500)
    satin = plain(
        "satin ring", "#c3c4c6", 0.26, metal=1, grain=0.000008, grain_size=6000
    )
    black = plain("black glass", "#030304", 0.045, coat=1)
    case = turned(
        "case",
        [
            (0.0525, 0.0),
            (0.0525, 0.0185),
            (0.0545, 0.0235),
            (0.059, 0.0258),
            (0.066, 0.0266),
            (0.1035, 0.0272),
            (0.1045, 0.0264),
            (0.1045, 0.0),
        ],
        VALVE,
        "-y",
        white,
        0.0011,
        160,
    )
    ring = turned(
        "wheel",
        [
            (0.1052, 0.0),
            (0.1052, 0.0268),
            (0.1064, 0.0278),
            (0.1246, 0.0278),
            (0.1262, 0.0268),
            (0.1262, 0.0),
        ],
        VALVE,
        "-y",
        satin,
        0.0005,
        1080,
    )
    knurled(ring, VALVE, "-y", 135, 0.00055, 0.0275)
    rim = turned(
        "rim",
        [
            (0.1268, 0.0),
            (0.1268, 0.0268),
            (0.1306, 0.0262),
            (0.1322, 0.0243),
            (0.1318, 0.0236),
            (0.1300, 0.0236),
            (0.1300, 0.0),
        ],
        VALVE,
        "-y",
        white,
        0.0007,
        160,
    )
    if cut_open:
        hollow = [
            (0.055, 0.0),
            (0.055, 0.0165),
            (0.057, 0.0215),
            (0.061, 0.0238),
            (0.067, 0.0244),
            (0.128, 0.0246),
            (0.128, 0.0),
        ]
        for part in (case, ring, rim):
            inside = metal.steel if part is ring else cut
            tool = turned("hollow", hollow, VALVE, "-y", inside, 0.0008)
            opening = turned(
                "opening",
                [(0.04, 0), (0.04, 0.009), (0.06, 0.009), (0.06, 0)],
                VALVE,
                "-y",
                inside,
                0,
            )
            rest = without(without(part, tool), opening)
            without(rest, _tool(inside))
        _inside(metal)
    turned(
        "face",
        [
            (0.1296, 0.0),
            (0.1296, 0.02345),
            (0.1311, 0.02345),
            (0.1318, 0.0226),
            (0.1323, 0.012),
            (0.1324, 0.0),
        ],
        VALVE,
        "-y",
        black,
        0.0002,
        160,
    )
    _lens()


def _lens() -> None:
    """Lay a domed glass over the display. Its ground edge splits the light into its colours."""
    turned(
        "lens",
        [
            (0.1331, 0.0),
            (0.1331, 0.0234),
            (0.1338, 0.0234),
            (0.1372, 0.0182),
            (0.1376, 0.0100),
            (0.1377, 0.0),
        ],
        VALVE,
        "-y",
        splitting_glass("lens", 1.52, 11),
        0.0001,
        160,
    )


def face() -> Face:
    """Build what lights up behind the black glass, without the number."""
    leds = []
    for index in range(LEDS):
        share = index / (LEDS - 1)
        turn = math.radians(225 - 270 * share)
        colour = _blend(("#c60404", "#ff9f1c", "#82e274"), share)
        light = shining(f"led {index:02}", colour, 0.0)
        bar = block("led", (0.0026, 0.0003, 0.0007), (0, 0, 0), light, 0.0001, 2)
        bar.matrix_world = Matrix.Translation(
            _along(0.1325, 0.0194 * math.cos(turn), 0.0194 * math.sin(turn))
        ) @ Matrix.Rotation(-turn, 4, "Y")
        leds.append(light)
    return Face(shining("digits", "#fff4e2", 5.0), leds)


def _blend(colours: tuple[str, ...], share: float) -> str:
    place = share * (len(colours) - 1)
    index = min(int(place), len(colours) - 2)
    pairs = zip(_bytes(colours[index]), _bytes(colours[index + 1]), strict=True)
    return "#" + "".join(
        f"{round(low + (high - low) * (place - index)):02x}" for low, high in pairs
    )


def _bytes(colour: str) -> list[int]:
    return [int(colour[index : index + 2], 16) for index in (1, 3, 5)]


def number_on(face: Face, text: str) -> bpy.types.Object:
    """Write a number on the thermostat.

    Parameters
    ----------
    face : Face
        The face that ``thermostat`` returned.
    text : str
        The number.
    """
    return words(
        f"valve {text}",
        text,
        0.0175,
        _along(0.1327, 0.0, 0.0002),
        FACING_THE_ROOM,
        face.glow,
        FONT,
    )


def light_up(face: Face, share: float, strength: float) -> None:
    """Light the bars around the number up to a share of the circle.

    Parameters
    ----------
    face : Face
        The face that ``thermostat`` returned.
    share : float
        From 0 to 1.
    strength : float
        How bright they are.
    """
    for index, light in enumerate(face.leds):
        lit = min(1.0, max(0.0, share * LEDS - index))
        brightness_of(light).default_value = strength * (0.012 + 0.988 * lit)


def _inside(metal: Metals) -> None:
    """Put motor, gear, batteries and board into the opened thermostat."""
    dark, red = (
        plain("motor", "#8f9499", 0.25, metal=1),
        plain("gear", "#e8e2d2", 0.4, soft=0.001),
    )
    board, chip = (
        plain("board", "#0d5a3c", 0.35, coat=0.6),
        plain("chip", "#0c0c0d", 0.4),
    )
    battery, copper = (
        plain("battery", "#17181a", 0.3, coat=0.4),
        plain("battery top", "#c98a3a", 0.25, metal=1),
    )
    seat = _along(0.0805)
    wheel = turned(
        "gear",
        [(0, 0.0036), (0, 0.0118), (0.0042, 0.0118), (0.0042, 0.0036)],
        seat,
        "-y",
        red,
        0.0003,
        504,
    )
    knurled(wheel, seat, "-y", 42, 0.0011, 0.0112)
    turned(
        "gear hub",
        [(0.0042, 0.0036), (0.0042, 0.0062), (0.0105, 0.0062), (0.0105, 0.0036)],
        seat,
        "-y",
        red,
        0.0004,
    )
    small = _along(0.0800, 0.0138)
    pinion = turned(
        "pinion",
        [(0, 0), (0, 0.0036), (0.0062, 0.0036), (0.0062, 0)],
        small,
        "-y",
        metal.brass,
        0.0002,
        240,
    )
    knurled(pinion, small, "-y", 12, 0.0010, 0.0033)
    turned(
        "motor",
        [
            (0, 0),
            (0, 0.0072),
            (0.0265, 0.0072),
            (0.0265, 0.003),
            (0.0285, 0.003),
            (0.0285, 0),
        ],
        _along(0.0885, 0.0138),
        "-y",
        dark,
        0.0008,
    )
    turned(
        "motor shaft",
        [(0, 0), (0, 0.0011), (0.012, 0.0011), (0.012, 0)],
        _along(0.079, 0.0138),
        "-y",
        metal.steel,
        0.0002,
        32,
    )
    turned(
        "battery",
        [(0, 0), (0, 0.0071), (0.037, 0.0071), (0.037, 0)],
        _along(0.0885, -0.0138),
        "-y",
        battery,
        0.0009,
    )
    turned(
        "battery top",
        [(0, 0), (0, 0.0071), (0.0075, 0.0071), (0.0075, 0)],
        _along(0.0808, -0.0138),
        "-y",
        copper,
        0.0009,
    )
    turned(
        "battery pole",
        [(0, 0), (0, 0.0026), (0.0018, 0.0026), (0.0018, 0)],
        _along(0.0790, -0.0138),
        "-y",
        metal.steel,
        0.0004,
    )
    block("board", (0.043, 0.062, 0.0012), _along(0.0945, 0, -0.0105), board, 0.0003, 2)
    for aside, along, size in (
        (-0.004, 0.071, 0.006),
        (0.006, 0.113, 0.008),
        (-0.013, 0.118, 0.004),
        (0.004, 0.070, 0.003),
    ):
        block(
            "chip", (size, size, 0.0012), _along(along, aside, -0.0093), chip, 0.0002, 2
        )


def room_sensor(at: Point, turn: float, numbers: Sequence[str]) -> bpy.types.Object:
    """Build a small room thermometer that stands on a table.

    Parameters
    ----------
    at : Point
        The place on the table under it.
    turn : float
        Where it looks, in degrees around z. At 0 it looks to -y.
    numbers : Sequence[str]
        The numbers its display can show. Each becomes an object of its own.
    """
    white = plain(
        "sensor case", "#f0efeb", 0.3, grain=0.00001, grain_size=5000, soft=0.0012
    )
    paper, ink = plain("paper", "#cfd0c9", 0.5), plain("ink", "#141516", 0.6)
    holder = bpy.data.objects.new("sensor", None)
    bpy.context.scene.collection.objects.link(holder)
    high = 0.0275
    parts = [
        block("sensor case", (0.052, 0.0135, 0.052), (0, 0, high), white, 0.0062, 8),
        block(
            "sensor display",
            (0.0405, 0.0006, 0.0405),
            (0, -0.00665, high),
            paper,
            0.0028,
            6,
        ),
        words(
            "sensor unit",
            "°C",
            0.0058,
            (0.0145, -0.00705, high - 0.0092),
            FACING_THE_ROOM,
            ink,
            FONT,
        ),
        block(
            "sensor humidity",
            (0.017, 0.0003, 0.0011),
            (-0.0085, -0.00700, high - 0.0098),
            ink,
            0.0002,
            2,
        ),
        block("sensor foot", (0.03, 0.022, 0.0028), (0, 0.003, 0.0014), white, 0.001),
    ]
    parts += [
        words(
            f"sensor {number}",
            number,
            0.0172,
            (-0.0012, -0.00705, high + 0.0035),
            FACING_THE_ROOM,
            ink,
            FONT,
        )
        for number in numbers
    ]
    for part in parts:
        part.parent = holder
    return moved(holder, at, (-4, 0, turn))


def tablet(at: Point, turn: float, screen: Path) -> bpy.types.Object:
    """Build a tablet on a stand that shows Home Assistant.

    Parameters
    ----------
    at : Point
        The place on the table under it.
    turn : float
        Where it looks, in degrees around z. At 0 it looks to -y.
    screen : Path
        The picture on it, 16 by 10.
    """
    frame = plain(
        "tablet case", "#2a2c30", 0.3, metal=1, grain=0.000006, grain_size=7000
    )
    black = plain("tablet glass", "#020203", 0.05, coat=1)
    holder = bpy.data.objects.new("tablet", None)
    bpy.context.scene.collection.objects.link(holder)
    shown = picture("tablet screen", screen, 1.0)
    face = grid(
        "tablet picture",
        (1, 1),
        lambda u, v: (-0.112 + 0.224 * u, -0.00425, 0.02 + 0.14 * v),
        shown,
    )
    parts = [
        block("tablet case", (0.248, 0.0072, 0.164), (0, 0, 0.09), frame, 0.003, 6),
        block(
            "tablet glass", (0.243, 0.001, 0.159), (0, -0.0036, 0.09), black, 0.0004, 3
        ),
        face,
    ]
    for part in parts:
        part.parent = holder
    foot = plain("tablet stand", "#8a8c90", 0.28, metal=1)
    turned(
        "tablet foot",
        [(0, 0), (0, 0.055), (0.006, 0.055), (0.006, 0)],
        (at[0], at[1] + 0.03, at[2]),
        "z",
        foot,
        0.002,
    )
    tube(
        "tablet arm",
        [
            (at[0], at[1] + 0.035, at[2] + 0.004),
            (at[0], at[1] + 0.055, at[2] + 0.07),
            (at[0], at[1] + 0.036, at[2] + 0.1),
        ],
        0.006,
        foot,
        0.02,
    )
    return moved(holder, (at[0], at[1], at[2] + 0.02), (-14, 0, turn))
