"""The cut crystal in the window, and the rainbow it throws into the room.

Cycles bends every colour differently inside the crystal, so its facets glitter
in all colours. The spots of light on the walls are beyond it: hardly any path
from a wall finds the way through the crystal back to the sun. So the way is
calculated here, from the sun through the crystal. The result is a lamp in the
middle of the crystal that shines in another colour in every direction.
"""

import math

import bmesh
import bpy
from materials import plain, splitting_glass
from mathutils import Euler, Vector
import numpy as np
from shapes import Point, thing_of, tube

CRYSTAL: Point = (-0.43, 3.36, 1.6)
"""Its middle. It hangs from the rail of the curtains, in front of the window that stays shut."""

SUN = Euler((math.radians(-44), math.radians(24), 0))
"""How the lamp of the sun is turned."""

RAIL = 2.35
SIZE = 0.036
SIDES = 10
RINGS = ((0.0, -1.3), (0.6, -0.62), (1.0, 0.0), (0.74, 0.5), (0.4, 0.72))
"""The distance from the axis and the height of each ring of corners, for a size of 1."""

INDEX, SPREAD = 1.58, 0.075
"""How strongly it bends yellow light, and how much more it bends violet than red."""

RAYS = 5_000_000
BOUNCES = 7
WIDE = 2048
"""How many pixels the picture of the directions is wide. One degree is about six of them."""

FAINT_SHOWS = 0.6
"""Below 1 the faint spots get brighter and the glaring ones darker, as the eye sees them."""

VIOLET, RED = 0.41, 0.68
"""The ends of the rainbow, in thousandths of a millimetre."""


def corners() -> list[list[Vector]]:
    """Return the corners of the crystal around the origin, ring by ring."""
    rings = []
    for number, (away, high) in enumerate(RINGS):
        turns = [
            2 * math.pi * (side + 0.5 * (number % 2)) / SIDES for side in range(SIDES)
        ]
        ring = [
            Vector((away * math.cos(turn), away * math.sin(turn), high)) * SIZE
            for turn in turns
        ]
        rings.append(ring if away else ring[:1])
    return rings


def hang_up() -> None:
    """Hang the crystal into the window and set up the lamp of its rainbow."""
    shape = bmesh.new()
    for ring in corners():
        for corner in ring:
            shape.verts.new(corner)
    bmesh.ops.convex_hull(shape, input=shape.verts)
    bmesh.ops.recalc_face_normals(shape, faces=shape.faces)
    planes = np.array(
        [(*face.normal, face.normal.dot(face.verts[0].co)) for face in shape.faces]
    )
    mesh = bpy.data.meshes.new("crystal")
    shape.to_mesh(mesh)
    shape.free()
    crystal = thing_of("crystal", mesh, splitting_glass("crystal", INDEX, 9))
    crystal.location = CRYSTAL
    crystal.visible_shadow = False
    x, y, z = CRYSTAL
    steel = plain("crystal hook", "#b9b8b4", 0.24, metal=1)
    tube(
        "crystal thread",
        [(x, y, z + 0.72 * SIZE), (x, y, RAIL)],
        0.0007,
        steel,
        sides=2,
    )
    way = SUN.to_matrix() @ Vector((0, 0, -1))
    _lamp(_directions(planes, np.array(way)))


def _colour_of(wave: np.ndarray) -> np.ndarray:
    """Return the colour of light of one wave length as linear RGB, after the fit of Wyman, Sloan and Shirley."""

    def bell(middle: float, left: float, right: float) -> np.ndarray:
        away = (wave * 1000 - middle) / np.where(wave * 1000 < middle, left, right)
        return np.exp(-0.5 * away * away)

    eye = np.stack(
        (
            1.056 * bell(599.8, 37.9, 31.0)
            + 0.362 * bell(442.0, 16.0, 26.7)
            - 0.065 * bell(501.1, 20.4, 26.2),
            0.821 * bell(568.8, 46.9, 40.5) + 0.286 * bell(530.9, 16.3, 31.1),
            1.217 * bell(437.0, 11.8, 36.0) + 0.681 * bell(459.0, 26.0, 13.8),
        ),
        axis=1,
    )
    screen = np.array(
        (
            (3.2406, -1.5372, -0.4986),
            (-0.9689, 1.8758, 0.0415),
            (0.0557, -0.2040, 1.0570),
        )
    )
    return np.maximum(eye @ screen.T, 0)


def _directions(planes: np.ndarray, way: np.ndarray) -> np.ndarray:
    """Follow the light of the sun through the crystal and count how much leaves in every direction."""
    chance = np.random.default_rng(3)
    normals, distances = planes[:, :3], planes[:, 3]
    aside = np.cross(way, (0.3, 0.1, 1.0))
    aside /= np.linalg.norm(aside)
    up = np.cross(way, aside)
    start = chance.uniform(-1.35, 1.35, (RAYS, 2)) * SIZE
    at = start[:, :1] * aside + start[:, 1:] * up - way * SIZE * 4
    ways = np.repeat(way[None], RAYS, axis=0)
    wave = chance.uniform(VIOLET, RED, RAYS)
    bend = INDEX + SPREAD * (_steepness(wave) - 0.5)

    slant, gap = ways @ normals.T, distances - at @ normals.T
    with np.errstate(divide="ignore", invalid="ignore"):
        reach = gap / slant
    enters = np.where(slant < 0, reach, -np.inf)
    first = enters.argmax(axis=1)
    distance = enters.max(axis=1)
    hits = distance < np.where(slant > 0, reach, np.inf).min(axis=1)
    at, ways, wave, bend, first = (
        values[hits]
        for values in (at + ways * distance[:, None], ways, wave, bend, first)
    )
    inside, _ = _bent(ways, normals[first], 1 / bend)
    ways = inside
    picture = np.zeros((WIDE // 2, WIDE, 3))
    for _ in range(BOUNCES):
        slant, gap = ways @ normals.T, distances - at @ normals.T
        with np.errstate(divide="ignore", invalid="ignore"):
            reach = np.where(slant > 1e-9, np.maximum(gap, 0) / slant, np.inf)
        side = reach.argmin(axis=1)
        at = at + ways * reach.min(axis=1)[:, None]
        outside, mirrored = _bent(ways, -normals[side], bend)
        leaves = chance.uniform(size=len(ways)) > mirrored
        _count(picture, outside[leaves], _colour_of(wave[leaves]))
        stays = ~leaves
        normal = normals[side][stays]
        ways = ways[stays] - 2 * (ways[stays] * normal).sum(axis=1)[:, None] * normal
        at, wave, bend = at[stays], wave[stays], bend[stays]
    return picture / _colour_of(np.linspace(VIOLET, RED, 400)).mean(axis=0) / RAYS


def _steepness(wave: np.ndarray) -> np.ndarray:
    """Return 0 for red and 1 for violet. Glass splits the violet end further than the red one."""
    return (wave**-2 - RED**-2) / (VIOLET**-2 - RED**-2)


def _bent(
    ways: np.ndarray, normals: np.ndarray, ratio: np.ndarray
) -> tuple[np.ndarray, np.ndarray]:
    """Return where light goes on behind a surface, and the share that the surface mirrors. The normals point against the light."""
    cos = -(ways * normals).sum(axis=1)
    rest = 1 - ratio**2 * (1 - cos**2)
    behind = np.sqrt(np.maximum(rest, 0))
    bent = ratio[:, None] * ways + (ratio * cos - behind)[:, None] * normals
    across = ((ratio * cos - behind) / (ratio * cos + behind)) ** 2
    along = ((cos - ratio * behind) / (cos + ratio * behind)) ** 2
    return bent, np.where(rest <= 0, 1.0, (across + along) / 2)


def _count(picture: np.ndarray, ways: np.ndarray, colours: np.ndarray) -> None:
    high, wide, _ = picture.shape
    column = (np.arctan2(ways[:, 1], -ways[:, 0]) / (2 * np.pi) + 0.5) * wide
    row = (np.arcsin(np.clip(ways[:, 2], -1, 1)) / np.pi + 0.5) * high
    place = np.minimum(row.astype(int), high - 1) * wide + column.astype(int) % wide
    for channel in range(3):
        picture[:, :, channel] += np.bincount(
            place, colours[:, channel], high * wide
        ).reshape(high, wide)


def _lamp(picture: np.ndarray) -> None:
    """Set up a lamp that shines in every direction as the picture says."""
    high, wide, _ = picture.shape
    whole = np.ones((high, wide, 4), dtype=np.float32)
    light = _soft(picture) * high * wide / 40
    bright = light.max(axis=2, keepdims=True)
    whole[:, :, :3] = light * np.maximum(bright, 1e-6) ** (FAINT_SHOWS - 1)
    image = bpy.data.images.new("rainbow", wide, high, float_buffer=True, is_data=True)
    image.pixels.foreach_set(whole.ravel())
    image.pack()
    light = bpy.data.lights.new("rainbow", "POINT")
    light.energy, light.shadow_soft_size = 0, 0.004
    light.use_nodes = True
    nodes, links = light.node_tree.nodes, light.node_tree.links
    around = nodes.new("ShaderNodeTexEnvironment")
    around.image = image
    links.new(
        nodes.new("ShaderNodeNewGeometry").outputs["Incoming"], around.inputs["Vector"]
    )
    links.new(around.outputs["Color"], nodes["Emission"].inputs["Color"])
    lamp = bpy.data.objects.new("rainbow", light)
    lamp.location = CRYSTAL
    lamp.visible_camera = lamp.visible_glossy = lamp.visible_transmission = False
    bpy.context.scene.collection.objects.link(lamp)


def _soft(picture: np.ndarray) -> np.ndarray:
    """Blur the picture as far as the sun is wide in the sky."""
    kernel = np.exp(-0.5 * (np.arange(-4, 5) / 1.5) ** 2)
    kernel /= kernel.sum()
    for axis in (0, 1):
        picture = sum(
            weight * np.roll(picture, step, axis)
            for step, weight in zip(range(-4, 5), kernel, strict=True)
        )
    return picture
