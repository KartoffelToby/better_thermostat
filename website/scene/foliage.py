"""The firs of the live model: a few large twigs in place of many small ones.

A scanned fir has seventeen thousand twigs. A phone cannot draw them, and the
picture of the light has no room for them. A tenth of the twigs stays and grows
until the tree is as dense as before. Each one gets a tiny square on the picture
of the light, a cell, and is lit evenly.
"""

import math

import bmesh
import bpy
from mathutils import Vector
import numpy as np
from shapes import thing_of

SHARE_THAT_STAYS = 0.085
LARGER = 2.5
FACES_OF_A_TWIG = 12
"""A part of the scan with more faces is wood that carries the twigs."""

CELL = 3
"""How many pixels wide and high a cell is."""

PIXELS = 2048
ROWS = 24
CELLS_HIGH = (ROWS * CELL) / PIXELS
"""The share of the picture of the light that belongs to the cells. It is its upper edge."""

IN_A_ROW = PIXELS // CELL


def needles(firs: list[bpy.types.Object]) -> list[bpy.types.Object]:
    """Thin the firs out and return their wood, as things of its own.

    Parameters
    ----------
    firs : list[bpy.types.Object]
        The scans. Only their twigs stay in them.
    """
    chance = np.random.default_rng(5)
    wood, cell = [], 0
    for fir in firs:
        wood.append(_wood_of(fir))
        cell = _thin_out(fir, chance, cell)
    if cell > IN_A_ROW * ROWS:
        raise ValueError(f"{cell} twigs need more than {ROWS} rows of cells")
    return wood


def _is_wood(fir: bpy.types.Object, index: int) -> bool:
    return "branches" in fir.material_slots[index].material.name


def _wood_of(fir: bpy.types.Object) -> bpy.types.Object:
    shape = bmesh.new()
    shape.from_mesh(fir.data)
    twigs = [face for face in shape.faces if not _is_wood(fir, face.material_index)]
    bmesh.ops.delete(shape, geom=twigs, context="FACES")
    mesh = fir.data.copy()
    shape.to_mesh(mesh)
    shape.free()
    return thing_of(f"{fir.name} wood", mesh, None)


def _islands(shape: bmesh.types.BMesh) -> list[list[bmesh.types.BMFace]]:
    found, islands = set(), []
    for first in shape.faces:
        if first in found:
            continue
        island, waiting = [], [first]
        found.add(first)
        while waiting:
            face = waiting.pop()
            island.append(face)
            beside = {other for edge in face.edges for other in edge.link_faces} - found
            found |= beside
            waiting.extend(beside)
        islands.append(island)
    return islands


def _thin_out(fir: bpy.types.Object, chance: np.random.Generator, cell: int) -> int:
    """Keep some twigs of a fir and give each its cell. Returns the first cell that is free."""
    shape = bmesh.new()
    shape.from_mesh(fir.data)
    wood = [face for face in shape.faces if _is_wood(fir, face.material_index)]
    bmesh.ops.delete(shape, geom=wood, context="FACES")
    islands = _islands(shape)
    stay = [
        island
        for island in islands
        if len(island) > FACES_OF_A_TWIG or chance.random() < SHARE_THAT_STAYS
    ]
    kept = {face for island in stay for face in island}
    gone = [face for face in shape.faces if face not in kept]
    for island in stay:
        if len(island) <= FACES_OF_A_TWIG:
            _grow({vertex for face in island for vertex in face.verts})
    bmesh.ops.delete(shape, geom=gone, context="FACES")
    bmesh.ops.dissolve_limit(
        shape,
        angle_limit=math.radians(60),
        verts=shape.verts,
        edges=shape.edges,
        delimit=set(),
    )
    bmesh.ops.triangulate(shape, faces=shape.faces)
    cell = _lay_on_cells(shape, cell)
    shape.to_mesh(fir.data)
    shape.free()
    return cell


def _grow(vertices: set[bmesh.types.BMVert]) -> None:
    middle = sum((vertex.co for vertex in vertices), Vector()) / len(vertices)
    for vertex in vertices:
        vertex.co = middle + (vertex.co - middle) * LARGER


def _lay_on_cells(shape: bmesh.types.BMesh, cell: int) -> int:
    on_scan = shape.loops.layers.uv["UVMap"]
    paint = shape.loops.layers.uv.new("paint")
    light = shape.loops.layers.uv.new("light")
    middles = shape.loops.layers.float_vector.new("cell middle")
    for island in _islands(shape):
        corners = [loop for face in island for loop in face.loops]
        places = np.array([corner[on_scan].uv for corner in corners])
        low, wide = places.min(axis=0), np.ptp(places, axis=0)
        inside = (places - low) / np.maximum(wide, 1e-6)
        column, row = cell % IN_A_ROW, cell // IN_A_ROW
        start = np.array((column * CELL, PIXELS - (row + 1) * CELL))
        middle = (start + CELL / 2) / PIXELS
        for corner, place, on_picture in zip(
            corners, inside, np.clip(places - np.floor(low), 0, 1), strict=True
        ):
            corner[paint].uv = on_picture
            corner[light].uv = (start + place * CELL) / PIXELS
            corner[middles] = (*middle, 0)
        cell += 1
    return cell
