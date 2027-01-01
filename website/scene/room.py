"""The living room on a winter evening: walls, window, furniture and what lies around."""

import math
from pathlib import Path
import random

import bmesh
import bpy
import crystal
import devices
import hub
from lamps import COLD, WARM, bulb, softbox
import materials
from materials import glass, picture, plain, scanned
from mathutils import Matrix, Vector
from shapes import (
    Point,
    block,
    grid,
    lay_out,
    moved,
    plane,
    settled,
    stuffed,
    thing_of,
    tube,
    turned,
    upholstered,
)

LEFT, RIGHT, FRONT, WALL, CEILING = -3.4, 3.2, -2.6, 3.5, 3.05
WINDOW = (-0.75, 0.55, 0.95, 2.2)
"""Where the window starts and ends, and its lower and upper edge."""

HINGE: Point = (WINDOW[1] - 0.055, WALL + 0.08, 0)
"""The axis around which the window's wing turns."""

OUTSIDE = 3.86
LAMP: Point = (2.92, 3.02, 1.42)
"""The middle of the shade of the floor lamp."""

SENSOR: Point = (2.62, 2.62, 0.5525)
"""The place under the room sensor, on the small table beside the sofa."""

TABLET: Point = (1.26, 3.2, 0.51)
"""The place under the tablet, on the sideboard."""

HUB: Point = (1.65, 3.13, 0.51)
"""The place under the Home Assistant Green, on the sideboard beside the tablet."""

CONTACT: Point = (-0.121, 3.573, 1.64)
"""The middle of the sensor on the window, on the surface of the wing that stays shut."""

SOFA_LEFT, SOFA_RIGHT = 2.3, 0.3
"""How far the sofa reaches along the right wall."""


def scan(
    name: str, at: Point, turn: float = 0.0, size: float = 1.0, only: str = ""
) -> list[bpy.types.Object]:
    """Put a scanned piece of furniture into the room.

    Parameters
    ----------
    name : str
        Its name in ``scans.json``.
    at : Point
        Where it stands.
    turn : float
        How it is turned around z, in degrees.
    size : float
        Its size, 1 is real.
    only : str
        Takes only the parts whose name contains this.
    """
    with bpy.data.libraries.load(str(materials.scans / name / f"{name}.blend")) as (
        there,
        here,
    ):
        here.objects = [part for part in there.objects if only in part]
    place = Matrix.LocRotScale(
        Vector(at), Matrix.Rotation(math.radians(turn), 3, "Z"), Vector((size,) * 3)
    )
    for part in here.objects:
        bpy.context.scene.collection.objects.link(part)
    parts = [part for part in here.objects if part.type == "MESH"]
    bpy.context.view_layer.update()
    stands = [part.matrix_world.copy() for part in parts]
    for part, stand in zip(parts, stands, strict=True):
        part.constraints.clear()
        part.matrix_world = place @ stand
    for guide in set(here.objects) - set(parts):
        bpy.data.objects.remove(guide)
    return parts


def _paint() -> bpy.types.Material:
    return scanned(
        "painted_plaster_wall",
        tint="#46534c",
        bright=1.5,
        rough=(0.45, 1.0),
        relief=0.55,
    )


def open_sides() -> None:
    """Build what the model leaves out: the ceiling and two walls."""
    white, paint = plain("ceiling paint", "#cfc8ba", 0.8), _paint()
    deep, wide, tile = WALL - FRONT, RIGHT - LEFT, 1.8
    plane("ceiling", (LEFT, FRONT, CEILING), (wide, 0, 0), (0, deep, 0), white, tile)
    plane("wall left", (LEFT, FRONT, 0), (0, deep, 0), (0, 0, CEILING), paint, tile)
    plane("wall front", (LEFT, FRONT, 0), (wide, 0, 0), (0, 0, CEILING), paint, tile)
    _skirting((LEFT, FRONT), (LEFT, WALL))


def walls(left_end: float, front_end: float, high: float) -> None:
    """Build the floor, the wall around the hole for the window and the one behind the sofa.

    Parameters
    ----------
    left_end : float
        Where the room ends on the left.
    front_end : float
        Where it ends towards the camera.
    high : float
        How high the walls are.
    """
    floor = scanned(
        "herringbone_parquet",
        bright=0.62,
        rough=(0.12, 0.6),
        relief=0.6,
        coat=0.6,
        coat_rough=0.09,
    )
    paint, tile, deep = _paint(), 1.8, WALL - front_end
    (left, right, low, top) = WINDOW
    plane(
        "floor",
        (left_end, front_end, 0),
        (RIGHT - left_end, 0, 0),
        (0, deep, 0),
        floor,
        1.7,
    )
    plane("wall right", (RIGHT, front_end, 0), (0, deep, 0), (0, 0, high), paint, tile)
    for corner, width, height in (
        ((left_end, 0), left - left_end, high),
        ((right, 0), RIGHT - right, high),
        ((left, 0), right - left, low),
        ((left, top), right - left, high - top),
    ):
        x, z = corner
        plane("wall window", (x, WALL, z), (width, 0, 0), (0, 0, height), paint, tile)
    reveal = OUTSIDE - WALL
    for start, along, up in (
        ((left, WALL, low), (0, reveal, 0), (0, 0, top - low)),
        ((right, WALL, low), (0, reveal, 0), (0, 0, top - low)),
        ((left, WALL, top), (right - left, 0, 0), (0, reveal, 0)),
        ((left, WALL, low), (right - left, 0, 0), (0, reveal, 0)),
    ):
        plane("reveal", start, along, up, paint, tile)
    _skirting((left_end, WALL), (RIGHT, WALL))
    _skirting((RIGHT, front_end), (RIGHT, WALL))


def _skirting(start: tuple[float, float], end: tuple[float, float]) -> None:
    along_x = start[1] == end[1]
    middle = ((start[0] + end[0]) / 2, (start[1] + end[1]) / 2, 0.045)
    long = abs(end[0] - start[0]) + abs(end[1] - start[1])
    size = (long, 0.03, 0.09) if along_x else (0.03, long, 0.09)
    block("skirting", size, middle, plain("skirting paint", "#4d5a53", 0.4), 0.003)


def window() -> None:
    """Build the window. Its right wing hangs on the empty ``wing`` and opens into the room."""
    lacquer = plain(
        "window lacquer", "#dcd9d0", 0.28, coat=0.2, grain=0.00002, grain_size=500
    )
    rubber, steel = (
        plain("seal", "#151515", 0.6),
        plain("handle", "#b9b8b4", 0.24, metal=1),
    )
    pane = glass("window glass")
    left, right, low, top = WINDOW
    y, thick = WALL + 0.13, 0.07
    middle_x, middle_z = (left + right) / 2, (low + top) / 2
    for x in (left + 0.03, right - 0.03):
        block("frame", (0.06, thick, top - low), (x, y, middle_z), lacquer, 0.004)
    for z in (low + 0.03, top - 0.03):
        block(
            "frame",
            (right - left - 0.1204, thick, 0.06),
            (middle_x, y, z),
            lacquer,
            0.004,
        )
    block(
        "frame",
        (0.07, thick, top - low - 0.1204),
        (middle_x, y, middle_z),
        lacquer,
        0.004,
    )
    hinge = bpy.data.objects.new("wing", None)
    hinge.location = HINGE
    bpy.context.scene.collection.objects.link(hinge)
    bpy.context.view_layer.update()
    for wing, (start, end) in {
        "left": (left + 0.05, middle_x - 0.005),
        "right": (middle_x + 0.005, right - 0.05),
    }.items():
        parts = _wing(wing, start, end, y - 0.028, (lacquer, rubber, pane))
        if wing == "right":
            parts += _handle(start + 0.032, y - 0.064, middle_z - 0.05, steel)
            for part in parts:
                part.parent = hinge
                part.matrix_parent_inverse = hinge.matrix_world.inverted()
    sill = scanned("oak_veneer_01", bright=0.75, rough=(0.2, 0.75), coat=0.15)
    lay_out(
        block(
            "sill",
            (right - left + 0.1, 0.27, 0.028),
            (middle_x, WALL + 0.035, low - 0.012),
            sill,
            0.004,
        ),
        0.9,
    )
    stone = plain("outer sill", "#8b8c8c", 0.5)
    block(
        "outer sill",
        (right - left + 0.06, 0.26, 0.03),
        (middle_x, OUTSIDE - 0.02, low + 0.0),
        stone,
        0.004,
    )
    _snow_on_the_sill()


def _wing(
    name: str,
    start: float,
    end: float,
    y: float,
    made_of: tuple[bpy.types.Material, ...],
) -> list[bpy.types.Object]:
    lacquer, rubber, pane = made_of
    low, top = WINDOW[2] + 0.045, WINDOW[3] - 0.045
    wide, middle_x, middle_z = 0.062, (start + end) / 2, (low + top) / 2
    parts = [
        block(
            f"{name} wing",
            (wide, 0.058, top - low),
            (x, y, middle_z),
            lacquer,
            0.006,
            6,
        )
        for x in (start + wide / 2, end - wide / 2)
    ]
    parts += [
        block(
            f"{name} wing",
            (end - start - 2 * wide - 0.0004, 0.058, wide),
            (middle_x, y, z),
            lacquer,
            0.006,
            6,
        )
        for z in (low + wide / 2, top - wide / 2)
    ]
    inner = (end - start - 2 * wide, top - low - 2 * wide)
    parts.append(
        block(
            f"{name} pane",
            (inner[0] + 0.01, 0.005, inner[1] + 0.01),
            (middle_x, y + 0.006, middle_z),
            pane,
            0,
        )
    )
    for x in (start + wide + 0.0015, end - wide - 0.0015):
        parts.append(
            block(
                f"{name} seal",
                (0.004, 0.02, inner[1]),
                (x, y + 0.004, middle_z),
                rubber,
                0.001,
                2,
            )
        )
    for z in (low + wide + 0.0015, top - wide - 0.0015):
        parts.append(
            block(
                f"{name} seal",
                (inner[0], 0.02, 0.004),
                (middle_x, y + 0.004, z),
                rubber,
                0.001,
                2,
            )
        )
    return parts


def _handle(
    x: float, y: float, z: float, steel: bpy.types.Material
) -> list[bpy.types.Object]:
    plate = block(
        "handle plate", (0.028, 0.009, 0.068), (x, y - 0.002, z), steel, 0.004, 6
    )
    neck = turned(
        "handle neck",
        [(0, 0), (0, 0.0095), (0.034, 0.0085), (0.034, 0)],
        (x, y - 0.004, z),
        "-y",
        steel,
        0.001,
        48,
    )
    grip = tube(
        "handle grip",
        [
            (x, y - 0.034, z + 0.006),
            (x, y - 0.046, z - 0.02),
            (x, y - 0.046, z - 0.115),
        ],
        0.0082,
        steel,
        0.018,
    )
    grip = settled(grip)
    grip.data.shade_smooth()
    return [plate, neck, grip]


def _snow_on_the_sill() -> None:
    chance = random.Random(4)
    left, right, low, _ = WINDOW
    waves = [
        (chance.uniform(3, 26), chance.uniform(3, 26), chance.uniform(0, 6))
        for _ in range(14)
    ]

    def place(u: float, v: float) -> Point:
        x, y = left - 0.03 + (right - left + 0.06) * u, OUTSIDE - 0.13 + 0.24 * v
        edge = min(1.0, min(v, 1 - v) * 7) ** 0.5
        bumps = sum(math.sin(a * x + b * y + c) / (a + b) for a, b, c in waves)
        return (
            x,
            y,
            low + 0.012 + edge * (0.045 + 0.05 * bumps + 0.018 * math.sin(2.3 * x)),
        )

    snow = scanned("snow_02", tint="#e9f1ff", bright=1.4, rough=(0.4, 1.0), relief=1.2)
    grid("snow on the sill", (260, 50), place, snow, (4, 0.8))


def curtains() -> None:
    """Hang two linen curtains beside the window."""
    linen = scanned(
        "rough_linen",
        tint="#a89f8c",
        bright=1.7,
        rough=(0.6, 1.0),
        see_through=0.35,
        sheen=0.25,
    )
    rail = plain("rail", "#17181a", 0.35, metal=1)
    tube("rail", [(-1.62, WALL - 0.09, 2.36), (1.12, WALL - 0.09, 2.36)], 0.011, rail)
    for index, (start, end) in enumerate(((-1.55, -1.08), (0.63, 0.98))):
        chance = random.Random(20 + index)
        folds = [(chance.uniform(0.8, 1.2), chance.uniform(0, 6)) for _ in range(4)]

        def place(
            u: float,
            v: float,
            start: float = start,
            end: float = end,
            folds: list[tuple[float, float]] = folds,
        ) -> Point:
            count = (end - start) / 0.075
            open_out = 1 - v
            wave = math.sin(
                2 * math.pi * count * u + 0.7 * math.sin(3 * v + folds[0][1]) * open_out
            )
            slow = (
                sum(
                    math.sin(2 * math.pi * scale * 2 * u + phase + 1.6 * open_out)
                    for scale, phase in folds
                )
                / 4
            )
            depth = 0.026 + 0.018 * open_out
            spread = 1 + 0.06 * open_out
            x = (
                (start + end) / 2
                + (end - start) * (u - 0.5) * spread
                + 0.012 * slow * open_out
            )
            return (
                x,
                WALL - 0.09 + depth * wave + 0.02 * slow * open_out,
                0.012 + 2.33 * v,
            )

        grid("curtain", (240, 60), place, linen, ((end - start) * 5, 7))


def sideboard() -> None:
    """Set up the sideboard with what stands on it and the picture above it."""
    scan("modern_wooden_cabinet", (1.78, 3.24, 0), 0, 0.75)
    devices.tablet(TABLET, -14, SCREEN)
    hub.green(HUB, -24, LOGO)
    top = TABLET[2]
    scan("ceramic_vase_01", (2.36, 3.26, top), 30, 0.62)
    scan("dry_branches_medium_01", (2.36, 3.26, top + 0.2), 40, 0.32, only="_a")
    _lying_books(
        (1.96, 3.23, top),
        ("hardcover_01_cover62", "hardcover_01_cover83", "hardcover_01_cover41"),
        8,
    )
    frame = scan("hanging_picture_frame_01", (1.86, WALL - 0.002, 1.52), 0, 0.86)[0]
    for slot in frame.material_slots:
        if slot.material.name.startswith("hanging_picture_frame_01_artwork"):
            slot.material = _artwork()


SCREEN = Path()
"""The picture on the tablet. ``film.py`` sets it before it builds the room."""

LOGO = Path()
"""The logo of Better Thermostat. ``film.py`` sets it before it builds the room."""

ART = Path()
"""The picture on the wall. ``film.py`` sets it before it builds the room."""


def _artwork() -> bpy.types.Material:
    material = picture("artwork", ART, 0.0)
    tree = material.node_tree
    image = next(node for node in tree.nodes if node.type == "TEX_IMAGE")
    wide, high = image.image.size
    if wide != high:
        raise ValueError(
            f"{ART.name} has {wide} by {high} pixels. The frame shows the middle two thirds"
            " of a square picture, and any other shape gets stretched. Make it square."
        )
    surface = tree.nodes["Principled BSDF"]
    tree.links.new(image.outputs["Color"], surface.inputs["Base Color"])
    surface.inputs["Roughness"].default_value = 0.7
    return material


def _lying_books(at: Point, names: tuple[str, ...], seed: int) -> None:
    chance, high = random.Random(seed), at[2]
    for name in names:
        (book,) = scan("decorative_book_set_01", (0, 0, 0), only=f"book_{name}")
        thick = book.dimensions.x
        turn = Matrix.Rotation(math.radians(chance.uniform(-9, 9) + 90), 4, "Z")
        lying = Matrix.Rotation(math.radians(90), 4, "Y")
        centred = Matrix.Translation((0, 0, -0.115))
        book.matrix_world = (
            Matrix.Translation((at[0], at[1], high + thick / 2))
            @ turn
            @ lying
            @ centred
        )
        high += thick


def sofa() -> None:
    """Build the sofa along the right wall with its cushions and a throw."""
    cover = scanned(
        "curly_teddy_natural",
        tint="#b9ad99",
        bright=1.5,
        rough=(0.7, 1.0),
        relief=1.6,
        sheen=0.3,
    )
    oak = plain("sofa leg", "#3a2517", 0.4)
    back, front = RIGHT - 0.1, RIGHT - 1.04
    low, seat = 0.13, 0.31
    long, middle_y = SOFA_LEFT - SOFA_RIGHT, (SOFA_LEFT + SOFA_RIGHT) / 2
    arm = 0.15
    tile = 0.5
    body = [
        block(
            "sofa base",
            (back - front - 0.03, long - arm, seat - low),
            ((back + front) / 2, middle_y, (seat + low) / 2),
            cover,
            0.03,
            8,
        ),
        block(
            "sofa back",
            (0.17, long - 0.02, 0.6),
            (back - 0.085, middle_y, low + 0.3),
            cover,
            0.05,
            10,
        ),
    ]
    for y in (SOFA_LEFT - arm / 2, SOFA_RIGHT + arm / 2):
        body.append(
            block(
                "sofa arm",
                (back - front, arm, 0.45),
                ((back + front) / 2, y, low + 0.225),
                cover,
                0.05,
                10,
            )
        )
    for part in body:
        lay_out(part, tile)
    for x in (front + 0.1, back - 0.1):
        for y in (SOFA_LEFT - 0.12, SOFA_RIGHT + 0.12):
            turned(
                "sofa leg",
                [(0, 0), (0, 0.013), (low + 0.01, 0.019), (low + 0.01, 0)],
                (x, y, 0),
                "z",
                oak,
                0.002,
                40,
            )
    wide = (long - 2 * arm) / 2
    for index, y in enumerate((middle_y - wide / 2, middle_y + wide / 2)):
        moved(
            upholstered(
                "seat cushion",
                (0.74, wide - 0.008, 0.155),
                cover,
                0.03,
                3 + index,
                tile,
            ),
            (front + 0.385, y, seat + 0.085),
            (0, 0, 0),
        )
        moved(
            upholstered(
                "back cushion",
                (0.15, wide - 0.014, 0.42),
                cover,
                0.035,
                7 + index,
                tile,
            ),
            (back - 0.27, y, seat + 0.36),
            (0, 13, 0),
        )
    velvet = scanned(
        "velour_velvet", tint="#8a4a24", bright=1.9, rough=(0.5, 1.0), sheen=0.6
    )
    linen = scanned(
        "knitted_fleece",
        tint="#c9bda6",
        bright=1.5,
        rough=(0.7, 1.0),
        relief=1.4,
        sheen=0.3,
    )
    moved(
        stuffed("pillow", (0.42, 0.09, 0.42), velvet, 2.4, 12, 0.35),
        (front + 0.44, SOFA_LEFT - 0.36, seat + 0.36),
        (-14, 18, -52),
    )
    moved(
        stuffed("pillow", (0.36, 0.08, 0.36), linen, 2.4, 13, 0.3),
        (front + 0.36, SOFA_LEFT - 0.62, seat + 0.32),
        (-10, 24, -70),
    )
    _throw([*body], front, seat)


def _throw(under: list[bpy.types.Object], front: float, seat: float) -> None:
    """Drop a wool blanket over the near arm of the sofa."""
    for part in under:
        part.modifiers.new("collision", "COLLISION")
        part.collision.thickness_outer = 0.006
        part.collision.cloth_friction = 40
    lift = block(
        "seat",
        (0.74, 1.6, 0.15),
        (front + 0.385, 1.3, seat + 0.09),
        under[0].data.materials[0],
        0.05,
        6,
    )
    lift.modifiers.new("collision", "COLLISION")
    lift.collision.thickness_outer = 0.01
    wool = scanned(
        "poly_wool_herringbone",
        tint="#b8662f",
        bright=2.6,
        rough=(0.75, 1.0),
        relief=1.5,
        sheen=0.5,
    )
    turn = math.radians(8)

    def place(u: float, v: float) -> Point:
        x, y = (u - 0.5) * 0.62, (v - 0.5) * 1.15
        return (
            front + 0.4 + x * math.cos(turn) - y * math.sin(turn),
            SOFA_RIGHT + 0.16 + x * math.sin(turn) + y * math.cos(turn),
            0.72 + 0.02 * math.sin(9 * x + 5 * y),
        )

    throw = grid("throw", (52, 96), place, wool, (2.2, 4))
    cloth = throw.modifiers.new("cloth", "CLOTH")
    settings = cloth.settings
    settings.quality, settings.mass, settings.air_damping = 5, 0.35, 2
    settings.tension_stiffness = settings.compression_stiffness = 12
    settings.bending_stiffness = 0.15
    cloth.collision_settings.use_collision = True
    cloth.collision_settings.distance_min = 0.005
    cloth.point_cache.frame_end = 70
    for frame in range(1, 71):
        bpy.context.scene.frame_set(frame)
    throw = settled(throw)
    bpy.context.scene.frame_set(1)
    thick = throw.modifiers.new("thick", "SOLIDIFY")
    thick.thickness = 0.005
    smooth = throw.modifiers.new("smooth", "SUBSURF")
    smooth.levels = smooth.render_levels = 1
    throw.data.shade_smooth()
    bpy.data.objects.remove(lift)
    for part in under:
        part.modifiers.clear()


def around_the_sofa() -> None:
    """Set up lamp, side table, coffee table, rug and what lies on them."""
    _floor_lamp()
    x, y, z = SENSOR
    walnut = scanned("black_walnut_veneer_01", bright=0.42, rough=(0.15, 0.7), coat=0.2)
    black = plain("table frame", "#141517", 0.35, metal=1)
    table_x, table_y = x + 0.06, y + 0.04
    lay_out(
        turned(
            "side table",
            [(0, 0), (0, 0.21), (0.022, 0.21), (0.022, 0)],
            (table_x, table_y, z - 0.022),
            "z",
            walnut,
            0.004,
            160,
        ),
        0.7,
    )
    tube(
        "side table leg",
        [(table_x + 0.05, table_y, 0.01), (table_x + 0.05, table_y, z - 0.02)],
        0.011,
        black,
    )
    turned(
        "side table foot",
        [(0, 0), (0, 0.14), (0.01, 0.14), (0.01, 0)],
        (table_x + 0.03, table_y, 0),
        "z",
        black,
        0.002,
    )
    wool = scanned(
        "poly_wool_herringbone",
        tint="#8f8371",
        bright=2.0,
        rough=(0.75, 1.0),
        relief=2.2,
        sheen=0.3,
    )
    lay_out(block("rug", (2.3, 2.7, 0.014), (1.25, 1.2, 0.007), wool, 0.006, 4), 0.5)
    scan("coffee_table_round_01", (1.25, 1.35, 0.02), 20, 0.62)
    mug((1.36, 1.5, 0.325))
    scan("mid_century_lounge_chair", (-1.75, 2.05, 0), 136, 0.95)
    clay = plain("pot", "#8a8073", 0.7, grain=0.0004, grain_size=160)
    turned(
        "pot",
        [(0, 0), (0, 0.13), (0.3, 0.185), (0.3, 0.17), (0.26, 0.165), (0.26, 0)],
        (-2.55, 3.0, 0),
        "z",
        clay,
        0.008,
    )
    for part in scan("pachira_aquatica_01", (0, 0, 0), only="_c"):
        part.matrix_world = (
            Matrix.Translation((-2.55, 3.0, 0.24))
            @ Matrix.Rotation(1.2, 4, "Z")
            @ Matrix.Scale(1.15, 4)
            @ Matrix.Translation((-1.98, 0, 0))
            @ part.matrix_world
        )


def mug(at: Point) -> None:
    """Put a mug of tea on a table.

    Parameters
    ----------
    at : Point
        The place under it.
    """
    glaze = plain("glaze", "#2c3f42", 0.16, coat=0.8, grain=0.0001, grain_size=120)
    tea = plain("tea", "#5a2208", 0.03)
    turned(
        "mug",
        [
            (0, 0),
            (0, 0.032),
            (0.012, 0.039),
            (0.088, 0.041),
            (0.0885, 0.0375),
            (0.012, 0.035),
            (0.01, 0),
        ],
        at,
        "z",
        glaze,
        0.0022,
    )
    turned("tea", [(0.074, 0), (0.074, 0.0372)], at, "z", tea, 0)
    x, y, z = at
    tube(
        "mug handle",
        [
            (x + 0.037, y, z + 0.075),
            (x + 0.07, y, z + 0.07),
            (x + 0.066, y, z + 0.026),
            (x + 0.037, y, z + 0.022),
        ],
        0.0052,
        glaze,
        0.016,
    )


def _floor_lamp() -> None:
    x, y, z = LAMP
    black = plain("lamp stand", "#101113", 0.32, metal=1)
    linen = scanned(
        "rough_linen", tint="#e8d9bd", bright=1.75, rough=(0.7, 1.0), see_through=0.5
    )
    low, high, wide = z - 0.15, z + 0.15, 0.2

    def place(u: float, v: float) -> Point:
        turn = 2 * math.pi * u
        radius = wide * (1 - 0.14 * v)
        return (
            x + radius * math.cos(turn),
            y + radius * math.sin(turn),
            low + (high - low) * v,
        )

    grid("shade", (128, 8), place, linen, (6, 1.5))
    for height, radius in ((low, wide), (high, wide * 0.86)):
        points = [
            (
                x + radius * math.cos(a / 48 * 2 * math.pi),
                y + radius * math.sin(a / 48 * 2 * math.pi),
                height,
            )
            for a in range(49)
        ]
        tube("shade ring", points, 0.0022, black)
    tube("lamp stand", [(x, y, 0.02), (x, y, z - 0.03)], 0.0085, black)
    turned(
        "lamp foot",
        [(0, 0), (0, 0.145), (0.018, 0.14), (0.022, 0.01), (0.022, 0)],
        (x, y, 0),
        "z",
        black,
        0.004,
    )
    bulb("lamp", (x, y, z), 26, WARM, 0.045)
    softbox(
        "lamp glow",
        (x - 0.9, y - 0.35, 2.25),
        (2.2, 1.2, 0.45),
        (0.9, 0.9),
        20,
        WARM,
        mirrored=False,
    )


def lights() -> None:
    """Put the lamps of the photographer into the room. The shots set their strength."""
    left, right, low, top = WINDOW
    middle = (left + right) / 2
    softbox(
        "sky",
        (middle, OUTSIDE + 0.35, (low + top) / 2 + 0.25),
        (middle, 1.0, 0.7),
        (1.7, 1.7),
        60,
        COLD,
        mirrored=False,
    )
    front, back = devices.RADIATOR_DEPTH
    between = (sum(devices.RADIATOR) / 2, (front + back) / 2)
    softbox(
        "heat up",
        (*between, 0.735),
        (*between, 2.0),
        (1.15, 0.07),
        10,
        2100,
        mirrored=False,
    )
    softbox(
        "heat out",
        (between[0], front - 0.02, 0.4),
        (between[0], 0.0, 0.1),
        (1.15, 0.5),
        10,
        2100,
        mirrored=False,
    )
    softbox(
        "fill", (-1.4, -1.9, 2.3), (1.4, 2.0, 0.6), (2.2, 1.4), 12, 4200, mirrored=False
    )


def houses() -> None:
    """Light a few windows far away. Out of focus they become the round spots of an evening."""
    chance = random.Random(11)
    warm = [
        materials.shining(f"far window {index}", colour, 60)
        for index, colour in enumerate(("#ffb45e", "#ffd08a", "#ff9238"))
    ]
    for _ in range(26):
        away = chance.uniform(26, 60)
        shape = bmesh.new()
        bmesh.ops.create_icosphere(
            shape, subdivisions=2, radius=chance.uniform(0.05, 0.13) * away / 40
        )
        mesh = bpy.data.meshes.new("far window")
        shape.to_mesh(mesh)
        shape.free()
        side = chance.uniform(-0.62, 0.62)
        light = thing_of("far window", mesh, chance.choice(warm))
        light.location = (away * side, 3.5 + away, chance.uniform(0.6, 4.2))
        light.visible_diffuse = light.visible_glossy = False


def build() -> None:
    """Build everything in the room, without the walls."""
    sofa()
    window()
    hub.window_sensor(CONTACT, bpy.data.objects["wing"])
    curtains()
    crystal.hang_up()
    sideboard()
    around_the_sofa()
    houses()
    lights()
