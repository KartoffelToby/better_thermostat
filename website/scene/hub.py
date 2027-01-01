"""The two devices that people overlook: the hub on the sideboard and the sensor on the window.

The hub is a Home Assistant Green, a little larger than the real one so that it
can be made out in the model: a black ribbed heat sink with a green circuit
board under a frosted lid.
"""

from collections.abc import Sequence
import math
from pathlib import Path
import random

import bmesh
import bpy
from materials import css, frosted, picture, plain, shining
from mathutils import Matrix, Vector
from shapes import Point, block, grid, thing_of, tube

LARGER = 1.5
WIDE = 0.112
"""How wide and deep the real hub is, in metres."""

DOT, DOTS_APART = 0.00062, 0.00215
HOUSE = ((0, 0.5), (0.5, 0.04), (0.5, -0.42), (-0.5, -0.42), (-0.5, 0.04))
KNOTS = ((0.0, 0.14), (-0.2, -0.06), (0.2, -0.13))
STEMS = (
    ((0.0, -0.42), (0.0, 0.14)),
    ((0.0, -0.25), (-0.2, -0.06)),
    ((0.0, -0.32), (0.2, -0.13)),
)
"""The logo of Home Assistant for a width of 1: a house with a small tree in it."""


def green(at: Point, turn: float, sticker: Path) -> None:
    """Put a Home Assistant Green on a table.

    Parameters
    ----------
    at : Point
        The place under it.
    turn : float
        Where its front looks, in degrees around z. At 0 it looks to -y.
    sticker : Path
        The logo of Better Thermostat, which sticks on the lid.
    """
    black = plain("hub heat sink", "#0d0e10", 0.36, metal=0.6)
    board = plain("hub board", "#2f7d5c", 0.4, coat=0.3)
    chip = plain("hub chip", "#17181a", 0.45)
    steel = plain("hub socket", "#b4b6ba", 0.25, metal=1)
    brass = plain("hub screw", "#c79a52", 0.3, metal=1)
    lid = frosted("hub lid", 0.27)
    lid["seen as"] = css("#a7cdb4")
    chance = random.Random(4)
    parts = [
        block("hub plate", (0.110, 0.110, 0.0042), (0, 0, 0.0098), black, 0.0012, 3)
    ]
    parts += [
        block("hub rib", (0.0024, 0.108, 0.008), (x, 0, 0.0045), black, 0.0004, 2)
        for x in (-0.0525 + 0.105 * index / 20 for index in range(21))
    ]
    parts.append(
        block("hub board", (0.1, 0.1, 0.0014), (0, 0, 0.0142), board, 0.0002, 2)
    )
    for _ in range(26):
        size = chance.choice((0.003, 0.005, 0.009, 0.013))
        where = (chance.uniform(-0.04, 0.04), chance.uniform(-0.04, 0.03), 0.0158)
        parts.append(
            block("hub chip", (size, size * 0.8, 0.0018), where, chip, 0.0002, 2)
        )
    for x, wide in ((-0.032, 0.016), (-0.008, 0.014), (0.016, 0.015), (0.036, 0.01)):
        parts.append(
            block(
                "hub socket", (wide, 0.014, 0.0115), (x, 0.046, 0.0205), steel, 0.0005
            )
        )
    for x in (-0.0475, 0.0475):
        for y in (-0.0475, 0.0475):
            parts.append(
                block("hub screw", (0.0042, 0.0042, 0.012), (x, y, 0.02), brass, 0.0012)
            )
    parts.append(block("hub lid", (WIDE, WIDE, 0.0195), (0, 0, 0.0222), lid, 0.0062, 8))
    parts.append(_logo(shining("hub logo", "#dff6ff", 0.55), 0.03205))
    for x, colour in ((-0.043, "#f4fbff"), (-0.037, "#16ff5e"), (-0.031, "#ffb000")):
        parts.append(
            block(
                "hub light",
                (0.0026, 0.0016, 0.0026),
                (x, -0.0563, 0.0172),
                shining(f"hub light {colour}", colour, 2.6),
                0.0006,
                3,
            )
        )
    parts.append(
        grid(
            "hub sticker",
            (1, 1),
            lambda u, v: (0.0185 + 0.03 * u, -0.0485 + 0.03 * v, 0.0322),
            _cut_out(picture("hub sticker", sticker, 0.35)),
        )
    )
    cable = plain("hub cable", "#0b0c0d", 0.55)
    for x, away in ((-0.032, 0.03), (0.036, -0.02)):
        parts.append(
            tube(
                "hub cable",
                [
                    (x, 0.052, 0.02),
                    (x, 0.075, 0.02),
                    (x + away * 0.4, 0.115, 0.006),
                    (x + away, 0.17, 0.004),
                ],
                0.0022,
                cable,
                0.02,
            )
        )
    place = (
        Matrix.Translation(at)
        @ Matrix.Rotation(math.radians(turn), 4, "Z")
        @ Matrix.Scale(LARGER, 4)
    )
    for part in parts:
        part.matrix_world = place @ part.matrix_world


def _cut_out(material: bpy.types.Material) -> bpy.types.Material:
    """Leave out what is see-through in the picture of a material."""
    tree = material.node_tree
    image = next(node for node in tree.nodes if node.type == "TEX_IMAGE")
    surface = tree.nodes["Principled BSDF"]
    tree.links.new(image.outputs["Alpha"], surface.inputs["Alpha"])
    return material


def _logo(glow: bpy.types.Material, high: float) -> bpy.types.Object:
    """Lay the logo on the lid as a mosaic of dots."""
    wide = 0.058
    shape = bmesh.new()
    rows = round(1.1 * wide / DOTS_APART)
    for row in range(-rows, rows + 1):
        for column in range(-rows, rows + 1):
            x = (column + 0.5 * (row % 2)) * DOTS_APART
            y = row * DOTS_APART * math.sqrt(0.75)
            if _in_the_house(x / wide, y / wide):
                bmesh.ops.create_circle(
                    shape,
                    cap_ends=True,
                    segments=10,
                    radius=DOT,
                    matrix=Matrix.Translation((x - 0.004, y + 0.006, high)),
                )
    mesh = bpy.data.meshes.new("hub logo")
    shape.to_mesh(mesh)
    shape.free()
    return thing_of("hub logo", mesh, glow)


def _in_the_house(x: float, y: float) -> bool:
    here = Vector((x, y))
    inside = all(
        (Vector(after) - Vector(corner)).cross(here - Vector(corner)) <= 0
        for corner, after in zip(HOUSE, (*HOUSE[1:], HOUSE[0]), strict=True)
    )
    on_the_tree = any(_far(here, stem) < 0.035 for stem in STEMS) or any(
        (here - Vector(knot)).length < 0.085 for knot in KNOTS
    )
    return inside and not on_the_tree


def _far(here: Vector, stem: Sequence[tuple[float, float]]) -> float:
    start, end = (Vector(point) for point in stem)
    way = end - start
    share = min(1.0, max(0.0, (here - start).dot(way) / way.length_squared))
    return (here - start - way * share).length


def window_sensor(at: Point, wing: bpy.types.Object) -> None:
    """Stick a contact sensor on the window: the sensor on the wing that stays shut, its magnet on the one that opens.

    Parameters
    ----------
    at : Point
        The middle of the sensor, on the surface of the wing.
    wing : bpy.types.Object
        The hinge of the wing that opens.
    """
    white = plain(
        "contact case", "#f1f0ec", 0.3, grain=0.00001, grain_size=5000, soft=0.001
    )
    seam = plain("contact seam", "#8f9296", 0.5)
    light = shining("contact light", "#4aa8ff", 1.0)
    x, y, z = at
    block("contact", (0.03, 0.017, 0.092), (x, y - 0.0085, z), white, 0.0048, 8)
    block("contact seam", (0.0304, 0.0006, 0.0924), (x, y - 0.0052, z), seam, 0.0002)
    block("contact light", (0.0062, 0.001, 0.0062), (x, y - 0.0173, z + 0.028), light)
    magnet = block(
        "contact magnet",
        (0.0155, 0.0155, 0.046),
        (x + 0.0295, y - 0.0078, z),
        white,
        0.0042,
        8,
    )
    bpy.context.view_layer.update()
    magnet.parent = wing
    magnet.matrix_parent_inverse = wing.matrix_world.inverted()
