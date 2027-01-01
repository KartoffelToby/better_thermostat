"""The kinds of shapes the room is built from, in metres.

Every edge is rounded. A sharp edge catches no light, and nothing else gives a
rendered thing away as fast.
"""

from collections.abc import Callable, Sequence
import math
import random

import bmesh
import bpy
from mathutils import Matrix, Vector, noise

Point = tuple[float, float, float]
Profile = Sequence[tuple[float, float]]

SMOOTH_BELOW = math.radians(35)

LARGEST_PILLOW = 0.5
"""The cover of anything larger folds up in the simulation, and the cushion caves in."""

ALONG = {
    "x": Matrix.Rotation(math.radians(90), 4, "Y"),
    "-x": Matrix.Rotation(math.radians(-90), 4, "Y"),
    "y": Matrix.Rotation(math.radians(-90), 4, "X"),
    "-y": Matrix.Rotation(math.radians(90), 4, "X"),
    "z": Matrix.Identity(4),
}


def thing_of(
    name: str, mesh: bpy.types.Mesh, material: bpy.types.Material | None
) -> bpy.types.Object:
    """Put a mesh into the scene.

    Parameters
    ----------
    name : str
        The name of the new object.
    mesh : bpy.types.Mesh
        Its geometry.
    material : bpy.types.Material | None
        What it is made of. None keeps the materials of the mesh.
    """
    if material is not None:
        mesh.materials.clear()
        mesh.materials.append(material)
    thing = bpy.data.objects.new(name, mesh)
    bpy.context.scene.collection.objects.link(thing)
    return thing


def _from(name: str, shape: bmesh.types.BMesh) -> bpy.types.Mesh:
    bmesh.ops.recalc_face_normals(shape, faces=shape.faces)
    mesh = bpy.data.meshes.new(name)
    shape.to_mesh(mesh)
    shape.free()
    mesh.shade_smooth()
    mesh.set_sharp_from_angle(angle=SMOOTH_BELOW)
    return mesh


def rounded(
    profile: Profile, radius: float, steps: int = 4
) -> list[tuple[float, float]]:
    """Round the corners of an open line.

    Parameters
    ----------
    profile : Profile
        The corners of the line.
    radius : float
        How round they get. A short piece of the line gets a smaller radius.
    steps : int
        How many pieces one corner is made of.
    """
    corners = [Vector(corner) for corner in profile]
    line = [corners[0]]
    for before, corner, after in zip(corners, corners[1:], corners[2:], strict=False):
        room = min(
            radius, (before - corner).length * 0.48, (after - corner).length * 0.48
        )
        start = corner + (before - corner).normalized() * room
        end = corner + (after - corner).normalized() * room
        for step in range(steps + 1):
            share = step / steps
            line.append(start.lerp(corner, share).lerp(corner.lerp(end, share), share))
    line.append(corners[-1])
    return [(point.x, point.y) for point in line]


def turned(
    name: str,
    profile: Profile,
    at: Point,
    axis: str,
    material: bpy.types.Material,
    radius: float = 0.0006,
    sides: int = 128,
) -> bpy.types.Object:
    """Return a body of revolution, as a lathe makes it.

    Parameters
    ----------
    name : str
        The name of the new object.
    profile : Profile
        Pairs of the distance along the axis and the distance from it.
    at : Point
        Where the axis starts.
    axis : str
        Where it points: ``x``, ``-x``, ``y``, ``-y`` or ``z``.
    material : bpy.types.Material
        What it is made of.
    radius : float
        How round the edges are.
    sides : int
        How many flat sides the circle has.
    """
    line = rounded(profile, radius) if radius else list(profile)
    shape = bmesh.new()
    rings = []
    for along, away in line:
        if away < 1e-7:
            rings.append([shape.verts.new((0, 0, along))])
            continue
        turns = (2 * math.pi * side / sides for side in range(sides))
        rings.append(
            [
                shape.verts.new((away * math.cos(turn), away * math.sin(turn), along))
                for turn in turns
            ]
        )
    for low, high in zip(rings, rings[1:], strict=False):
        for side in range(sides):
            after = (side + 1) % sides
            corners = [
                low[side % len(low)],
                low[after % len(low)],
                high[after % len(high)],
                high[side % len(high)],
            ]
            corners = list(dict.fromkeys(corners))
            if len(corners) > 2:
                shape.faces.new(corners)
    bmesh.ops.transform(
        shape, matrix=Matrix.Translation(at) @ ALONG[axis], verts=shape.verts
    )
    return thing_of(name, _from(name, shape), material)


def knurled(
    thing: bpy.types.Object,
    at: Point,
    axis: str,
    teeth: int,
    depth: float,
    beyond: float,
) -> bpy.types.Object:
    """Press fine grooves into the outer wall of a turned part.

    Parameters
    ----------
    thing : bpy.types.Object
        A part that ``turned`` made, with several sides for each tooth.
    at : Point
        Where its axis starts.
    axis : str
        Where its axis points.
    teeth : int
        How many grooves go around it.
    depth : float
        How deep they are.
    beyond : float
        Only what is farther from the axis gets grooves.
    """
    there = Matrix.Translation(at) @ ALONG[axis]
    back = there.inverted()
    for vertex in thing.data.vertices:
        place = back @ vertex.co
        away = math.hypot(place.x, place.y)
        if away < beyond:
            continue
        turn = math.atan2(place.y, place.x)
        shorter = (away - depth * (0.5 + 0.5 * math.cos(turn * teeth)) ** 3) / away
        vertex.co = there @ Vector((place.x * shorter, place.y * shorter, place.z))
    thing.data.set_sharp_from_angle(angle=SMOOTH_BELOW)
    return thing


def copies(thing: bpy.types.Object, places: Sequence[Point]) -> list[bpy.types.Object]:
    """Put more of the same thing into the scene, each moved by one of the places.

    Parameters
    ----------
    thing : bpy.types.Object
        What is repeated. It stays where it is.
    places : Sequence[Point]
        How far each copy is moved.
    """
    more = []
    for place in places:
        copy = bpy.data.objects.new(thing.name, thing.data)
        copy.matrix_world = Matrix.Translation(place) @ thing.matrix_world
        bpy.context.scene.collection.objects.link(copy)
        more.append(copy)
    return more


def block(
    name: str,
    size: Point,
    at: Point,
    material: bpy.types.Material,
    radius: float = 0.003,
    steps: int = 4,
) -> bpy.types.Object:
    """Return a box with rounded edges.

    Parameters
    ----------
    name : str
        The name of the new object.
    size : Point
        Its width, depth and height.
    at : Point
        Its middle.
    material : bpy.types.Material
        What it is made of.
    radius : float
        How round the edges are. 0 leaves them sharp.
    steps : int
        How many pieces one edge is made of.
    """
    shape = bmesh.new()
    bmesh.ops.create_cube(shape, size=1)
    bmesh.ops.transform(
        shape,
        matrix=Matrix.Translation(at) @ Matrix.Diagonal((*size, 1)),
        verts=shape.verts,
    )
    if radius:
        bmesh.ops.bevel(
            shape,
            geom=shape.edges[:],
            offset=radius,
            segments=steps,
            profile=0.5,
            affect="EDGES",
        )
    return thing_of(name, _from(name, shape), material)


def plane(
    name: str,
    corner: Point,
    along: Point,
    up: Point,
    material: bpy.types.Material,
    tile: float,
) -> bpy.types.Object:
    """Return a flat piece with its texture laid out in real size.

    Parameters
    ----------
    name : str
        The name of the new object.
    corner : Point
        Where it starts.
    along : Point
        Its first side.
    up : Point
        Its second side.
    material : bpy.types.Material
        What it is made of.
    tile : float
        The width that one repeat of the texture covers.
    """
    start, right, high = Vector(corner), Vector(along), Vector(up)
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(
        [start, start + right, start + right + high, start + high], [], [(0, 1, 2, 3)]
    )
    layer = mesh.uv_layers.new(name="UVMap")
    wide, tall = right.length / tile, high.length / tile
    for corner_of_face, place in zip(
        layer.data, ((0, 0), (wide, 0), (wide, tall), (0, tall)), strict=True
    ):
        corner_of_face.uv = place
    return thing_of(name, mesh, material)


def grid(
    name: str,
    counts: tuple[int, int],
    place: Callable[[float, float], Point],
    material: bpy.types.Material,
    tiles: tuple[float, float] = (1, 1),
) -> bpy.types.Object:
    """Return a curved sheet.

    Parameters
    ----------
    name : str
        The name of the new object.
    counts : tuple[int, int]
        How many fields it has in both directions.
    place : Callable[[float, float], Point]
        Says for two shares from 0 to 1 where the sheet lies.
    material : bpy.types.Material
        What it is made of.
    tiles : tuple[float, float]
        How often the texture repeats in both directions.
    """
    wide, tall = counts
    points = [
        place(i / wide, j / tall) for j in range(tall + 1) for i in range(wide + 1)
    ]
    faces = [
        (
            j * (wide + 1) + i,
            j * (wide + 1) + i + 1,
            (j + 1) * (wide + 1) + i + 1,
            (j + 1) * (wide + 1) + i,
        )
        for j in range(tall)
        for i in range(wide)
    ]
    mesh = bpy.data.meshes.new(name)
    mesh.from_pydata(points, [], faces)
    layer = mesh.uv_layers.new(name="UVMap")
    for loop in mesh.loops:
        row, column = divmod(loop.vertex_index, wide + 1)
        layer.data[loop.index].uv = (column / wide * tiles[0], row / tall * tiles[1])
    mesh.shade_smooth()
    return thing_of(name, mesh, material)


def tube(
    name: str,
    points: Sequence[Point],
    radius: float,
    material: bpy.types.Material,
    bend: float = 0.0,
    sides: int = 12,
) -> bpy.types.Object:
    """Return a pipe or a wire along a line.

    Parameters
    ----------
    name : str
        The name of the new object.
    points : Sequence[Point]
        The corners of the line.
    radius : float
        Half its thickness.
    material : bpy.types.Material
        What it is made of.
    bend : float
        The radius of its bends.
    sides : int
        How round it is.
    """
    line = [Vector(point) for point in points]
    if bend:
        bent = [line[0]]
        for before, corner, after in zip(line, line[1:], line[2:], strict=False):
            start = corner + (before - corner).normalized() * bend
            end = corner + (after - corner).normalized() * bend
            bent += [
                start.lerp(corner, s / 10).lerp(corner.lerp(end, s / 10), s / 10)
                for s in range(11)
            ]
        line = [*bent, line[-1]]
    curve = bpy.data.curves.new(name, "CURVE")
    curve.dimensions = "3D"
    curve.bevel_depth = radius
    curve.bevel_resolution = sides
    curve.use_fill_caps = True
    spline = curve.splines.new("POLY")
    spline.points.add(len(line) - 1)
    for point, place in zip(spline.points, line, strict=True):
        point.co = (*place, 1)
    curve.materials.append(material)
    thing = bpy.data.objects.new(name, curve)
    bpy.context.scene.collection.objects.link(thing)
    return thing


def words(
    name: str,
    text: str,
    size: float,
    at: Point,
    turn: Matrix,
    material: bpy.types.Material,
    font: str,
) -> bpy.types.Object:
    """Return lettering that lies on a surface.

    Parameters
    ----------
    name : str
        The name of the new object.
    text : str
        What it says.
    size : float
        The height of its letters.
    at : Point
        The middle of the line.
    turn : Matrix
        How the surface is turned. Without a turn it lies on the ground.
    material : bpy.types.Material
        What it is made of.
    font : str
        The path of the font file.
    """
    curve = bpy.data.curves.new(name, "FONT")
    curve.body, curve.size = text, size
    curve.align_x, curve.align_y = "CENTER", "CENTER"
    curve.font = bpy.data.fonts.load(font, check_existing=True)
    curve.materials.append(material)
    thing = bpy.data.objects.new(name, curve)
    thing.matrix_world = Matrix.Translation(at) @ turn
    bpy.context.scene.collection.objects.link(thing)
    return thing


def settled(thing: bpy.types.Object) -> bpy.types.Object:
    """Turn modifiers, a curve or a transform into a plain mesh.

    Parameters
    ----------
    thing : bpy.types.Object
        The object to settle.
    """
    bpy.context.view_layer.update()
    mesh = bpy.data.meshes.new_from_object(
        thing.evaluated_get(bpy.context.evaluated_depsgraph_get()),
        depsgraph=bpy.context.evaluated_depsgraph_get(),
    )
    mesh.transform(thing.matrix_world)
    plain = bpy.data.objects.new(thing.name, mesh)
    bpy.context.scene.collection.objects.link(plain)
    bpy.data.objects.remove(thing)
    return plain


def without(thing: bpy.types.Object, tool: bpy.types.Object) -> bpy.types.Object:
    """Cut one solid out of another. The cut takes the material of the tool.

    Parameters
    ----------
    thing : bpy.types.Object
        The solid that loses a part.
    tool : bpy.types.Object
        The solid that takes the part away. It is used up.
    """
    cut = thing.modifiers.new("cut", "BOOLEAN")
    cut.operation, cut.solver, cut.object = "DIFFERENCE", "EXACT", tool
    cut.material_mode = "TRANSFER"
    rest = settled(thing)
    rest.data.set_sharp_from_angle(angle=SMOOTH_BELOW)
    bpy.data.objects.remove(tool)
    return rest


def stuffed(
    name: str,
    size: Point,
    material: bpy.types.Material,
    firmness: float,
    seed: int,
    tile: float = 0.3,
) -> bpy.types.Object:
    """Return a small pillow around the origin, blown up and wrinkled by a cloth simulation.

    Parameters
    ----------
    name : str
        The name of the new object.
    size : Point
        Its width, depth and height before it is filled.
    material : bpy.types.Material
        Its cover.
    firmness : float
        The pressure of the filling.
    seed : int
        Makes every cushion a little different.
    tile : float
        The width that one repeat of the texture covers.
    """
    if max(size) > LARGEST_PILLOW:
        raise ValueError(
            f'"{name}" is {max(size)} m wide and would cave in while it is blown up. '
            "Make it with upholstered()."
        )
    chance = random.Random(seed)
    shape = _fine_box(size)
    for vertex in shape.verts:
        vertex.co += Vector([chance.gauss(0, 0.0012) for _ in range(3)])
    thing = thing_of(name, _from(name, shape), material)
    cloth = thing.modifiers.new("cloth", "CLOTH")
    settings = cloth.settings
    settings.quality, settings.mass = 8, 0.25
    settings.tension_stiffness = settings.compression_stiffness = 60
    settings.bending_stiffness = 6
    settings.use_pressure, settings.uniform_pressure_force = True, firmness
    settings.shrink_min = -0.02
    settings.effector_weights.gravity = 0.0
    cloth.collision_settings.use_collision = False
    scene = bpy.context.scene
    cloth.point_cache.frame_start, cloth.point_cache.frame_end = 1, 30
    for frame in range(1, 31):
        scene.frame_set(frame)
    thing = settled(thing)
    scene.frame_set(1)
    round_off = thing.modifiers.new("round", "SUBSURF")
    round_off.levels = round_off.render_levels = 1
    lay_out(thing, tile)
    thing.data.shade_smooth()
    return thing


def upholstered(
    name: str,
    size: Point,
    material: bpy.types.Material,
    crown: float,
    seed: int,
    tile: float = 0.3,
) -> bpy.types.Object:
    """Return a cushion of firm foam around the origin. Its cover is taut and keeps its shape.

    Parameters
    ----------
    name : str
        The name of the new object.
    size : Point
        Its width, depth and height at the seams.
    material : bpy.types.Material
        Its cover.
    crown : float
        How far the middle of its two large sides stands out.
    seed : int
        Makes every cushion a little different.
    tile : float
        The width that one repeat of the texture covers.
    """
    flat = size.index(min(size))
    edge = 0.24 * size[flat]
    half = Vector(size) / 2
    inner = Vector([side - edge for side in half])
    shape = _fine_box(size)
    for vertex in shape.verts:
        place = vertex.co.copy()
        core = Vector(
            [max(-most, min(most, at)) for at, most in zip(place, inner, strict=True)]
        )
        outwards = (place - core).normalized()
        share = [at / most for at, most in zip(place, half, strict=True)]
        bulge = math.prod(
            1 - abs(share[axis]) ** 2.6 for axis in range(3) if axis != flat
        )
        soft = math.prod(1 - share[axis] ** 2 for axis in range(3) if axis != flat)
        beside = 0.18 * crown * (1 - share[flat] ** 2) * (1 - bulge)
        folds = noise.noise(place * 9 + Vector((seed * 7.3, 0, 0)))
        lumps = noise.noise(place * 3.5 + Vector((0, seed * 5.1, 0)))
        vertex.co = core + outwards * (
            edge + beside + 0.0035 * folds + 0.007 * lumps * soft
        )
        vertex.co[flat] += math.copysign(crown * bulge, share[flat]) * (
            abs(share[flat]) ** 1.5
        )
    thing = thing_of(name, _from(name, shape), material)
    round_off = thing.modifiers.new("round", "SUBSURF")
    round_off.levels = round_off.render_levels = 1
    lay_out(thing, tile)
    thing.data.shade_smooth()
    return thing


def _fine_box(size: Point) -> bmesh.types.BMesh:
    """Return a box around the origin whose sides are fine nets of squares."""
    shape = bmesh.new()
    bmesh.ops.create_cube(shape, size=1)
    bmesh.ops.transform(shape, matrix=Matrix.Diagonal((*size, 1)), verts=shape.verts)
    longest = max(size)
    for axis in range(3):
        cuts = max(2, round(size[axis] / longest * 44))
        edges = [
            edge
            for edge in shape.edges
            if abs((edge.verts[0].co - edge.verts[1].co).normalized()[axis]) > 0.99
        ]
        bmesh.ops.subdivide_edges(shape, edges=edges, cuts=cuts, use_grid_fill=True)
    return shape


def lay_out(thing: bpy.types.Object, tile: float) -> bpy.types.Object:
    """Lay a texture out over a thing from its six sides.

    Parameters
    ----------
    thing : bpy.types.Object
        The mesh object.
    tile : float
        The width that one repeat of the texture covers.
    """
    mesh = thing.data
    layer = mesh.uv_layers.get("UVMap") or mesh.uv_layers.new(name="UVMap")
    for face in mesh.polygons:
        away = max(range(3), key=lambda axis: abs(face.normal[axis]))
        first, second = ((1, 2), (0, 2), (0, 1))[away]
        for corner in face.loop_indices:
            place = mesh.vertices[mesh.loops[corner].vertex_index].co
            layer.data[corner].uv = (place[first] / tile, place[second] / tile)
    return thing


def moved(
    thing: bpy.types.Object, to: Point, turn: tuple[float, float, float] = (0, 0, 0)
) -> bpy.types.Object:
    """Place a thing, turned by three angles in degrees.

    Parameters
    ----------
    thing : bpy.types.Object
        The object to place.
    to : Point
        Where its origin goes.
    turn : tuple[float, float, float]
        The turn around x, y and z.
    """
    thing.location = to
    thing.rotation_euler = [math.radians(angle) for angle in turn]
    return thing
