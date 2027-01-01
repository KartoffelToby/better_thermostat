"""The room as a model: cut open, on a wooden base, in a dark studio.

The room inside is the one of ``room.py``. Two walls stay, the other two and the
ceiling are left out, and a strip of garden lies behind the window. It exists
twice, in winter and in summer.
"""

import math
import random

import bmesh
import bpy
from crystal import SUN
from devices import FONT
from lamps import leave_dark, softbox
from materials import css, plain, scanned, shining, splitting_glass
from mathutils import Matrix
import room
from room import OUTSIDE, RIGHT, WALL, scan
from shapes import Point, block, grid, lay_out, plane, thing_of, turned, without, words

LEFT, FRONT, HIGH = -2.9, -0.95, 2.6
"""Where the model is cut."""

THICK = 0.24
GARDEN_ENDS = 5.35
FLOOR_ENDS, BASE_ENDS = -0.17, -0.5
"""The lower side of the floor, and of the wooden base."""


def build() -> None:
    """Build the cut walls, the base and the studio around it."""
    room.walls(LEFT, FRONT, HIGH)
    cut = plain("cut wall", "#d9d2c3", 0.62, grain=0.0003, grain_size=260)
    _solid_walls(cut)
    _facade()
    middle_x, wide = (LEFT + RIGHT + THICK) / 2, RIGHT + THICK - LEFT
    oak = scanned("oak_veneer_01", bright=0.8, rough=(0.3, 0.8))
    lay_out(
        block(
            "floor edge",
            (wide, OUTSIDE - FRONT, 0.024),
            (middle_x, (OUTSIDE + FRONT) / 2, -0.0135),
            oak,
            0.002,
        ),
        0.6,
    )
    block(
        "floor slab",
        (wide - 0.004, OUTSIDE - FRONT - 0.004, -FLOOR_ENDS - 0.027),
        (middle_x, (OUTSIDE + FRONT) / 2, (FLOOR_ENDS - 0.027) / 2),
        cut,
        0.006,
    )
    _base(middle_x, wide)
    dark = plain("studio floor", "#050607", 0.1)
    grid(
        "studio floor",
        (1, 1),
        lambda u, v: (-40 + 80 * u, -40 + 80 * v, BASE_ENDS),
        dark,
    )
    _studio_lamps()
    _corner_to_eat()


def _corner_to_eat() -> None:
    """Fill the front of the room, which only the model shows."""
    x, y, high = -1.55, 0.1, 0.75
    scan("round_wooden_table_01", (x, y, 0), 12, high)
    scan("dining_chair_02", (x - 0.74, y - 0.02, 0), 97, 0.98)
    scan("dining_chair_02", (x + 0.12, y + 0.76, 0), -7, 0.98)
    scan("wooden_bowl_01", (x - 0.06, y + 0.03, high), 40, 0.95)
    room.mug((x + 0.27, y + 0.16, high))
    _carafe((x + 0.12, y - 0.2, high))
    scan("wicker_basket_01", (2.72, -0.18, 0), 84, 1.7)
    fur = plain("fur", "#121114", 0.62, grain=0.0012, grain_size=420)
    for cat in scan("concrete_cat_statue", (-0.52, 0.02, 0), -38, 1.3):
        cat.data.materials.clear()
        cat.data.materials.append(fur)


def _carafe(at: Point) -> None:
    """Put a glass carafe with water on the table. Its thick glass splits the light."""
    glass = splitting_glass("carafe", 1.52, 14)
    water = splitting_glass("water in the carafe", 1.33, 30)
    outside = [(0, 0.043), (0.05, 0.052), (0.12, 0.036), (0.17, 0.02), (0.23, 0.031)]
    inside = [
        (0.23, 0.027),
        (0.17, 0.0165),
        (0.12, 0.032),
        (0.05, 0.0475),
        (0.012, 0.04),
    ]
    turned("carafe", [(0, 0), *outside, *inside, (0.012, 0)], at, "z", glass, 0.006, 96)
    filled = [(0.0125, 0), (0.0125, 0.0395), (0.05, 0.047), (0.105, 0.0365), (0.105, 0)]
    turned("carafe water", filled, at, "z", water, 0.002, 96)


def _solid_walls(cut: bpy.types.Material) -> None:
    """Give both walls a body. It stands a hair behind the paint, so only its cut edges show."""
    hair = 0.002
    left, right, low, top = room.WINDOW
    back = block(
        "wall body",
        (RIGHT + THICK - LEFT, OUTSIDE - WALL - hair, HIGH),
        ((LEFT + RIGHT + THICK) / 2, (OUTSIDE + WALL + hair) / 2, HIGH / 2),
        cut,
        0.008,
    )
    hole = block(
        "hole",
        (right - left + 2 * hair, 2, top - low + 2 * hair),
        ((left + right) / 2, WALL, (low + top) / 2),
        cut,
        0,
    )
    without(back, hole)
    block(
        "wall body",
        (THICK - hair, WALL - FRONT + 0.01, HIGH),
        (RIGHT + (THICK + hair) / 2, (WALL + FRONT) / 2, HIGH / 2),
        cut,
        0.008,
    )


def _facade() -> None:
    """Lay bricks on the two sides of the house that somebody sees who walks around it."""
    bricks = scanned("brick_wall_04", bright=0.8, rough=(0.5, 1.0), relief=1.3)
    left, right, low, top = room.WINDOW
    y, end = OUTSIDE + 0.002, RIGHT + THICK
    for x, z, width, height in (
        (LEFT, 0, left - LEFT, HIGH),
        (right, 0, end - right, HIGH),
        (left, 0, right - left, low),
        (left, top, right - left, HIGH - top),
    ):
        start, along = (x + width, y, z), (-width, 0, 0)
        plane("facade", start, along, (0, 0, height), bricks, 0.95)
    start, along = (end + 0.002, FRONT, 0), (0, OUTSIDE - FRONT, 0)
    plane("facade", start, along, (0, 0, HIGH), bricks, 0.95)


def _base(middle_x: float, wide: float) -> None:
    walnut = scanned(
        "black_walnut_veneer_01",
        tint="#4a2d19",
        bright=1.5,
        rough=(0.2, 0.6),
        coat=0.7,
        coat_rough=0.07,
    )
    rim = 0.3
    front, back = FRONT - rim, GARDEN_ENDS + rim
    lay_out(
        block(
            "base",
            (wide + 2 * rim, back - front, FLOOR_ENDS - BASE_ENDS),
            (middle_x, (front + back) / 2, (FLOOR_ENDS + BASE_ENDS) / 2),
            walnut,
            0.022,
            6,
        ),
        1.4,
    )
    brass = plain("plaque", "#c79a52", 0.55, metal=0.55, grain=0.00006, grain_size=900)
    ink = plain("engraving", "#1b130a", 0.5)
    at = (middle_x, front - 0.004, (FLOOR_ENDS + BASE_ENDS) / 2)
    block("plaque", (1.36, 0.012, 0.15), at, brass, 0.005, 4)
    words(
        "engraving",
        "Better Thermostat",
        0.092,
        (at[0], at[1] - 0.0068, at[2] + 0.003),
        Matrix.Rotation(math.radians(90), 4, "X"),
        ink,
        FONT,
    )


def _studio_lamps() -> None:
    aim = (0.3, 1.6, 0.6)
    softbox("studio key", (-6.5, -5.5, 8.5), aim, (5, 4), 500, 5000, mirrored=False)
    softbox("studio rim", (6.5, 8.5, 6.0), aim, (3, 5), 420, 7600, mirrored=False)
    softbox("moon", (-3.5, -3.0, 9.0), aim, (1.6, 1.6), 0, 11500, mirrored=False)
    light = bpy.data.lights.new("sun", "SUN")
    light.energy, light.angle = 0, math.radians(1.2)
    light.use_temperature, light.temperature = True, 5200
    sun = bpy.data.objects.new("sun", light)
    sun.rotation_euler = SUN
    sun.visible_glossy = False
    bpy.context.scene.collection.objects.link(sun)
    leave_dark(sun, bpy.data.objects["studio floor"])
    softbox(
        "studio garden",
        (-1.5, 7.5, 5.0),
        (0.0, 4.4, 0.2),
        (3, 2),
        170,
        10500,
        mirrored=False,
    )


def _horizon(name: str, low: str, high: str, strength: float) -> None:
    """Close the garden with a painted sky, as model makers do. It ends below the top of the wall."""
    material = shining(f"{name} sky", low, strength)
    nodes, links = material.node_tree.nodes, material.node_tree.links
    place = nodes.new("ShaderNodeSeparateXYZ")
    links.new(nodes.new("ShaderNodeNewGeometry").outputs["Position"], place.inputs[0])
    share = nodes.new("ShaderNodeMapRange")
    share.inputs["From Max"].default_value = 1.7
    links.new(place.outputs["Z"], share.inputs["Value"])
    paint = nodes.new("ShaderNodeMix")
    paint.data_type = "RGBA"
    paint.inputs["A"].default_value = (*css(low), 1)
    paint.inputs["B"].default_value = (*css(high), 1)
    links.new(share.outputs["Result"], paint.inputs["Factor"])
    links.new(paint.outputs["Result"], nodes["Emission"].inputs["Color"])
    panel = grid(
        f"{name} sky",
        (24, 1),
        lambda u, v: (
            -1.0 + 3.8 * u,
            GARDEN_ENDS - 0.03 - 0.25 * (2 * u - 1) ** 2,
            1.72 * v,
        ),
        material,
    )
    panel.visible_diffuse = panel.visible_glossy = panel.visible_shadow = False


def winter_garden() -> None:
    """Lay snow behind the house, with small firs, a lantern and a gnome."""
    _horizon("winter", "#3c5d95", "#0f2148", 0.9)
    snow = scanned(
        "snow_02", tint="#e6eeff", bright=1.35, rough=(0.45, 1.0), relief=1.0
    )
    _ground("snow", snow, 0.055, 7)
    white = plain("snow on things", "#e9f0ff", 0.65, grain=0.002, grain_size=90)
    for name, x, y, size, turn in _TREES:
        for part in scan("fir_sapling", (0, 0, 0), only=name):
            _stand(part, (x, y, -0.03), size, turn)
            _covered_with(part, white)
    for part in scan("garden_gnome", (-0.42, 4.32, 0.02), 168, 0.85):
        _covered_with(part, white, 0.93)
    _lantern(white)


def summer_garden() -> None:
    """Lay grass behind the house, with the same firs."""
    _horizon("summer", "#d8ecff", "#6fb2ee", 1.6)
    grass = scanned("leafy_grass", bright=1.0, rough=(0.6, 1.0), relief=1.4)
    _ground("grass", grass, 0.02, 9)
    _blades()
    for name, x, y, size, turn in _TREES:
        for part in scan("fir_sapling", (0, 0, 0), only=name):
            _stand(part, (x, y, -0.03), size, turn)
    scan("garden_gnome", (-0.42, 4.32, 0.0), 168, 0.85)


_TREES = (
    ("_a", -1.75, 4.75, 1.5, 20),
    ("_b", 1.0, 5.0, 1.5, 130),
    ("_a", 2.05, 4.6, 1.75, 250),
    ("_c", -2.45, 4.4, 1.6, 80),
    ("_c", 1.35, 4.35, 1.3, 10),
)
"""The firs: variant, place, size and turn."""


def _stand(part: bpy.types.Object, at: Point, size: float, turn: float) -> None:
    """Move a plant from its place in the scan to a place in the garden."""
    here = part.matrix_world.translation.copy()
    part.matrix_world = (
        Matrix.Translation(at)
        @ Matrix.Rotation(math.radians(turn), 4, "Z")
        @ Matrix.Scale(size, 4)
        @ Matrix.Translation((-here.x, -here.y, -here.z))
        @ part.matrix_world
    )


def _ground(name: str, cover: bpy.types.Material, waves: float, seed: int) -> None:
    chance = random.Random(seed)
    ripples = [
        (chance.uniform(0.6, 5), chance.uniform(0.6, 5), chance.uniform(0, 6))
        for _ in range(12)
    ]
    left, right = LEFT, RIGHT + THICK
    front, back = OUTSIDE - 0.01, GARDEN_ENDS

    def place(u: float, v: float) -> Point:
        x, y = left + (right - left) * u, front + (back - front) * v
        inside = min(
            u * (right - left), (1 - u) * (right - left), (1 - v) * (back - front)
        )
        edge = min(1.0, inside / 0.16)
        hills = sum(math.sin(a * x + b * y + c) for a, b, c in ripples) / 12
        return (
            x,
            y,
            FLOOR_ENDS
            + (0.17 + waves + waves * 1.8 * hills) * math.sqrt(1 - (1 - edge) ** 2),
        )

    grid(name, (320, 90), place, cover, (6, 1.6))


def _covered_with(
    part: bpy.types.Object, snow: bpy.types.Material, from_slope: float = 0.45
) -> None:
    """Let snow lie on everything of a scan that looks up."""
    for slot in part.material_slots:
        slot.material = slot.material.copy()
        tree = slot.material.node_tree
        nodes, links = tree.nodes, tree.links
        end = next(node for node in nodes if node.type == "OUTPUT_MATERIAL")
        bare = end.inputs["Surface"].links[0].from_socket
        white = nodes.new("ShaderNodeBsdfDiffuse")
        white.inputs["Color"].default_value = (
            snow.node_tree.nodes["Principled BSDF"].inputs["Base Color"].default_value
        )
        up = nodes.new("ShaderNodeSeparateXYZ")
        links.new(nodes.new("ShaderNodeNewGeometry").outputs["Normal"], up.inputs[0])
        lies = nodes.new("ShaderNodeMapRange")
        lies.inputs["From Min"].default_value = from_slope
        lies.inputs["From Max"].default_value = min(1.0, from_slope + 0.25)
        links.new(up.outputs["Z"], lies.inputs["Value"])
        both = nodes.new("ShaderNodeMixShader")
        links.new(lies.outputs["Result"], both.inputs["Fac"])
        links.new(bare, both.inputs[1])
        links.new(white.outputs["BSDF"], both.inputs[2])
        links.new(both.outputs["Shader"], end.inputs["Surface"])


def _lantern(snow: bpy.types.Material) -> None:
    for part in scan("street_lamp_01", (0.42, 4.6, 0.0), 40, 0.42):
        _covered_with(part, snow, 0.8)
        top = max((part.matrix_world @ corner.co).z for corner in part.data.vertices)
        glow = shining("lantern glow", "#ffb765", 9)
        shape = bmesh.new()
        bmesh.ops.create_icosphere(shape, subdivisions=2, radius=0.045)
        mesh = bpy.data.meshes.new("lantern glow")
        shape.to_mesh(mesh)
        shape.free()
        ball = thing_of("lantern glow", mesh, glow)
        ball.location = (0.42, 4.6, top - 0.2)


def _blades() -> None:
    """Let real blades of grass grow on the summer garden."""
    chance = random.Random(12)
    green = plain("blade", "#4c7a2c", 0.5)
    shape = bmesh.new()
    left, right = LEFT + 0.05, RIGHT + THICK - 0.05
    for _ in range(26000):
        x, y = (
            chance.uniform(left, right),
            chance.uniform(OUTSIDE + 0.02, GARDEN_ENDS - 0.06),
        )
        turn, high = chance.uniform(0, 6.3), chance.uniform(0.03, 0.075)
        wide, lean = 0.0035, chance.uniform(0.2, 0.7) * high
        dx, dy = math.cos(turn), math.sin(turn)
        corners = [
            (x - dy * wide, y + dx * wide, 0),
            (x + dy * wide, y - dx * wide, 0),
            (x + dx * lean, y + dy * lean, high),
        ]
        shape.faces.new([shape.verts.new(corner) for corner in corners])
    mesh = bpy.data.meshes.new("blades")
    shape.to_mesh(mesh)
    shape.free()
    thing_of("blades", mesh, green)
