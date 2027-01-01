"""Leave out what nobody can see from around the model: undersides, backs and what stands in front of a wall.

It would cost the page time and take room on the pictures of the colours and the light.
"""

from collections.abc import Iterable, Iterator
import math

import bmesh
import bpy
from mathutils import Vector
from mathutils.bvhtree import BVHTree

MIDDLE = Vector((0.27, 2.2, 0.4))
FAR = 19.0
"""The point around which the camera turns, and how far it is away."""

STEPS_AROUND = 14
STEEPNESS = (0.42, 0.95, 0.14)
"""How high the camera stands, in radians. The usual height comes first."""

LARGE = 0.015
"""A face with more square metres is looked at in more points."""

HAIR = 0.0015


def eyes() -> list[Vector]:
    """Return where the camera can stand."""
    return [
        MIDDLE
        + FAR
        * Vector(
            (
                math.cos(steep) * math.cos(turn),
                math.cos(steep) * math.sin(turn),
                math.sin(steep),
            )
        )
        for steep in STEEPNESS
        for turn in (
            math.radians(-120) + 2 * math.pi * step / STEPS_AROUND
            for step in range(STEPS_AROUND)
        )
    ]


def drop_unseen(
    things: Iterable[bpy.types.Object], in_the_way: Iterable[bpy.types.Object]
) -> None:
    """Delete the faces that no camera around the model sees, and turn sheets to the side that is seen.

    Parameters
    ----------
    things : Iterable[bpy.types.Object]
        What loses its hidden faces.
    in_the_way : Iterable[bpy.types.Object]
        What can hide something. Leave out what is clear, moves or melts.
    """
    corners, faces = [], []
    for thing in in_the_way:
        start = len(corners)
        corners.extend(vertex.co.copy() for vertex in thing.data.vertices)
        faces.extend(
            [start + index for index in face.vertices] for face in thing.data.polygons
        )
    walls = BVHTree.FromPolygons(corners, faces)
    cameras = eyes()
    for thing in things:
        shape = bmesh.new()
        shape.from_mesh(thing.data)
        seen = {
            face for face in shape.faces if _turned_to_the_eyes(face, walls, cameras)
        }
        beside = {
            other for face in seen for edge in face.edges for other in edge.link_faces
        }
        hidden = [face for face in shape.faces if face not in beside]
        bmesh.ops.delete(shape, geom=hidden, context="FACES")
        shape.to_mesh(thing.data)
        shape.free()


def _turned_to_the_eyes(
    face: bmesh.types.BMFace, walls: BVHTree, cameras: list[Vector]
) -> bool:
    """Turn a face of a sheet to the side that is seen, and tell whether anybody sees it."""
    seen = _eyes_on(face, walls, cameras)
    if not _is_sheet(face):
        return seen > 0
    face.normal_flip()
    face.normal_update()
    behind = _eyes_on(face, walls, cameras)
    if behind <= seen:
        face.normal_flip()
        face.normal_update()
    return max(seen, behind) > 0


def _is_sheet(face: bmesh.types.BMFace) -> bool:
    """Tell whether a face is part of something without a back, like a painted wall."""
    return any(edge.is_boundary for edge in face.edges)


ENOUGH = 3
"""How many cameras have to see a face until it is clear that it counts."""


def _eyes_on(face: bmesh.types.BMFace, walls: BVHTree, cameras: list[Vector]) -> int:
    """Count the cameras that see a face, up to ``ENOUGH``."""
    points = list(_points_on(face))
    seen = 0
    for camera in cameras:
        if (camera - points[0]).dot(face.normal) <= 0:
            continue
        if any(_is_free(point, face.normal, camera, walls) for point in points):
            seen += 1
            if seen == ENOUGH:
                break
    return seen


def _is_free(point: Vector, normal: Vector, camera: Vector, walls: BVHTree) -> bool:
    way = (camera - point).normalized()
    return walls.ray_cast(point + normal * HAIR, way)[0] is None


def _points_on(face: bmesh.types.BMFace) -> Iterator[Vector]:
    middle = face.calc_center_median()
    yield middle
    for loop in face.loops:
        corner, after = loop.vert.co, loop.link_loop_next.vert.co
        yield middle.lerp(corner, 0.94)
        if face.calc_area() > LARGE:
            yield middle.lerp((corner + after) / 2, 0.94)
