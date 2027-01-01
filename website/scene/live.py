"""Turn the model of the room into one that a browser draws live.

Every step is a command of its own:

    blender --background --factory-startup --python scene/live.py -- <folder> model
    blender --background --factory-startup --python scene/live.py -- <folder> light

Both need ``<folder>/room.blend``, see ``film.py``. ``model`` reduces every thing to
the triangles that a phone can draw. It writes them to ``<folder>/live/room.glb``
and their colours to pictures beside it. ``light`` calculates how much light each
lamp throws on every surface. The page adds the lamps up, so that every one of
them can be dimmed on its own. ``--lamps`` picks some of them, for several
processes at once.
"""

import argparse
from collections.abc import Callable, Iterable
from dataclasses import dataclass, replace
import json
import math
from pathlib import Path
import shutil
import sys
import tempfile

import bmesh
import bpy
from bpy_extras.mesh_utils import mesh_linked_uv_islands
from mathutils import Vector
import numpy as np
import PyOpenColorIO

sys.path.insert(0, str(Path(__file__).parent))

from crystal import CRYSTAL
import devices
import diorama
from extras import EXTRAS
from foliage import CELLS_HIGH, needles
from lamps import leave_dark
from lighting import light_up
import room
from shapes import thing_of
from shots import FROM_THE_FRONT_LEFT, STATES, State, shots
from unseen import drop_unseen

CONTRAST = "Medium High Contrast"
PAINT, LIGHT, SCAN = "paint", "light", "UVMap"
"""The places on the picture of the colours, on that of the light, and on the scans."""

SIDE = 2048
"""How many pixels wide and high the pictures of the colours and of the light are."""

DARK = State(
    model=True, lamp=0, sky=0, fill=0, heat=0, studio=0, moon=0, sun=0, garden=0
)
LAMPS: dict[str, State] = {
    "lamp": replace(DARK, lamp=1),
    "heat": replace(DARK, heat=1),
    "sky": replace(DARK, sky=1),
    "studio": replace(DARK, studio=1),
    "moon": replace(DARK, moon=1),
    "sun": replace(DARK, sun=1, summer=True),
    "rainbow": replace(DARK, rainbow=1, summer=True),
    "evening": replace(DARK, fill=0.35),
}
"""The lamps that the page can dim. ``evening`` is what never changes in winter: the lantern and a little light from the front."""


@dataclass(frozen=True)
class Kind:
    """How a thing gets into the live model."""

    part: str
    """The part of the model that it belongs to. The page moves and colours whole parts."""
    triangles: int = 900
    paint: float = 1.0
    """How finely its colours are kept, compared to the others."""
    light: float = 1.0
    """How finely its light is kept."""
    lighter: float = 0.0
    """How much its fibres lighten its colour, seen from as flat as the page shows it."""
    thinned: tuple[int, int, int] | None = None
    """For a sheet from ``shapes.grid``: how many fields it is wide, and that only every so manieth column and row stays. Its lines stay straight that way."""


KINDS: tuple[tuple[str, Kind], ...] = (
    ("winter sky", Kind("scenery")),
    ("lantern glow", Kind("lantern")),
    ("left pane", Kind("glass")),
    ("right pane", Kind("wing glass")),
    ("left wing", Kind("window", 120)),
    ("left seal", Kind("window", 48)),
    ("frame", Kind("window", 120)),
    ("wall window", Kind("window", 64, 0.45, 0.9)),
    ("reveal", Kind("window", 64, 0.4, 0.9)),
    ("sill", Kind("window", 200)),
    ("rail", Kind("window", 200, 0.4, 0.5)),
    ("contact magnet", Kind("wing", 200, 1.2)),
    ("contact light", Kind("report", 24)),
    ("contact", Kind("window", 300, 1.2)),
    ("crystal thread", Kind("window", 40, 0.3, 0.3)),
    ("crystal", Kind("crystal")),
    ("carafe", Kind("crystal", 1600)),
    ("lens", Kind("crystal", 500)),
    ("hub logo", Kind("lights")),
    ("hub light", Kind("lights", 24)),
    ("hub sticker", Kind("sticker")),
    ("hub lid", Kind("room", 600, 1.6, 1.4)),
    ("hub", Kind("room", 60, 0.8, 0.8)),
    ("right wing", Kind("wing", 120)),
    ("right seal", Kind("wing", 48)),
    ("handle", Kind("wing", 260)),
    ("tablet picture", Kind("screen")),
    ("snow on the sill", Kind("snow", 1400, 0.4, 0.8)),
    ("snow", Kind("snow", 3600, 0.5, 0.7)),
    ("grass", Kind("grass", 1800, 0.7, 0.7)),
    ("garden_gnome", Kind("garden", 1500, 1.4, 0.8)),
    ("street_lamp", Kind("garden", 1300, 0.8, 0.7)),
    ("fir_sapling", Kind("needles")),
    ("pachira_aquatica_01_leaves", Kind("leaves", 5200, 1.0, 0.8)),
    ("curtain", Kind("cloth", 3200, 0.5, 0.8)),
    ("shade ring", Kind("room", 400)),
    ("shade", Kind("shade", 512)),
    ("floor edge", Kind("room", 300, 0.4, 0.4)),
    ("floor slab", Kind("room", 300, 0.2, 0.4)),
    ("floor", Kind("floor", light=1.15)),
    ("facade", Kind("bricks", light=0.45)),
    ("wall body", Kind("room", 700, 0.15, 0.4)),
    ("wall", Kind("room", 64, 0.45, 0.9)),
    ("base", Kind("room", 500, 0.8, 0.45)),
    ("engraving", Kind("room", 1300, 0.4, 0.3)),
    ("plaque", Kind("room", 200, 1.0, 0.6)),
    ("skirting", Kind("room", 60, 0.4, 0.6)),
    ("rug", Kind("room", 200, 0.9, 1.0, lighter=0.12)),
    ("radiator front", Kind("room", 3600, 0.8, 1.0, thinned=(900, 5, 9))),
    ("radiator back", Kind("room", 60, 0.2, 0.5)),
    ("fin", Kind("room", 12, 0.2, 0.4)),
    ("grille slat", Kind("room", 24, 0.4, 0.6)),
    ("sofa arm", Kind("room", 420)),
    ("sofa back", Kind("room", 420)),
    ("sofa base", Kind("room", 300)),
    ("sofa leg", Kind("room", 90, 0.5, 0.5)),
    ("seat cushion", Kind("room", 1200)),
    ("back cushion", Kind("room", 1000)),
    ("pillow", Kind("room", 900, 1.3, 1.2)),
    ("throw", Kind("room", 2800, 1.3, 1.1)),
    ("dining_chair", Kind("room", 2600)),
    ("mid_century_lounge_chair", Kind("room", 3600, 1.2, 1.1)),
    ("round_wooden_table_01_bolts", Kind("room", 60, 0.4, 0.4)),
    ("round_wooden_table", Kind("room", 2200, 1.3, 1.1)),
    ("coffee_table_round", Kind("room", 1500, 1.2, 1.2)),
    ("modern_wooden_cabinet_body", Kind("room", 2600, 1.2)),
    ("modern_wooden_cabinet_door", Kind("room", 1500, 1.4)),
    ("hanging_picture_frame", Kind("room", 700, 3.2)),
    ("book_", Kind("room", 500, 1.8)),
    ("wicker_basket", Kind("room", 2600, 1.2, 0.8)),
    ("wooden_bowl", Kind("room", 1400, 1.5)),
    ("concrete_cat_statue", Kind("room", 2000, 0.6, 1.4)),
    ("ceramic_vase", Kind("room", 1200)),
    ("dry_branches", Kind("room", 1500, 0.5, 0.5)),
    ("pachira_aquatica_01_bark", Kind("room", 1800, 1.0, 0.8)),
    ("mug handle", Kind("room", 120, 0.6, 0.5)),
    ("mug", Kind("room", 360)),
    ("tea", Kind("room", 32)),
    ("tablet", Kind("room", 240)),
    ("grille bar", Kind("room", 60, 0.4, 0.6)),
    ("lamp stand", Kind("room", 120, 0.4, 0.4)),
    ("lamp foot", Kind("room", 260)),
    ("side table", Kind("room", 420)),
    ("wheel", Kind("room", 400, 0.6, 0.6)),
    ("led", Kind("")),
    ("valve body", Kind("room", 500, 0.4, 0.5)),
    ("valve joint", Kind("room", 300, 0.4, 0.5)),
    ("valve nut", Kind("room", 120, 0.4, 0.5)),
    ("valve ", Kind("")),
    ("sensor display", Kind("room", 100)),
    ("sensor case", Kind("room", 200)),
    ("sensor foot", Kind("room", 100)),
    ("sensor", Kind("")),
    ("flake", Kind("")),
    ("blown", Kind("")),
    ("mote", Kind("")),
    ("hot air", Kind("")),
    ("signal", Kind("")),
    ("far window", Kind("")),
    ("studio floor", Kind("")),
    ("blades", Kind("")),
    ("summer sky", Kind("")),
)
"""What becomes of a thing, by the start of its name. An empty part leaves it out: the page draws it itself or nobody would see it."""

PAINTED = ("room", "window", "wing", "cloth", "shade", "garden", "snow", "grass")
"""The parts whose colours stand on the shared picture."""

SHADED = (*PAINTED, "floor", "bricks", "leaves", "needles")
"""The parts that the lamps light."""


STANDS_IN_THE_WAY = ("room", "window", "floor", "bricks")
"""The parts that can hide something. The others are clear, move or melt."""

HIDDEN_AT_TIMES = (*STANDS_IN_THE_WAY, "garden")
"""The parts that lose the faces which nobody sees."""


@dataclass(frozen=True)
class Tile:
    """A picture that repeats, or that a scan brings along for its leaves."""

    material: str
    side: int
    cut_out: bool = False


TILES = {
    "floor": Tile("herringbone_parquet", 1024),
    "bricks": Tile("brick_wall_04", 512),
    "leaves": Tile("pachira_aquatica_01_leaves", 512, cut_out=True),
    "needles": Tile("fir_sapling_twigs", 512, cut_out=True),
}


def arguments() -> argparse.Namespace:
    """Read what the command line asks for."""
    parser = argparse.ArgumentParser(prog="live.py")
    parser.add_argument("folder", type=Path)
    parser.add_argument("task", choices=("model", "paint", "light", "mirror"))
    parser.add_argument("--lamps", nargs="*", default=list(LAMPS), choices=LAMPS)
    parser.add_argument("--samples", type=int, default=32)
    parser.add_argument(
        "--side",
        type=int,
        default=SIDE,
        help="how many pixels wide the light is, less for a quick look",
    )
    return parser.parse_args(sys.argv[sys.argv.index("--") + 1 :])


def kind_of(thing: bpy.types.Object) -> Kind:
    """Return what becomes of a thing."""
    return next(
        (kind for start, kind in KINDS if thing.name.startswith(start)), Kind("room")
    )


def things_of_the_model() -> list[bpy.types.Object]:
    """Return what the model shows. The firs and the gnome are the ones without snow, because the page lets it melt."""
    left_out = {
        *bpy.data.collections["cut open"].objects,
        *bpy.data.collections["walls"].objects,
        *bpy.data.collections["open sides"].objects,
        *(thing for name in EXTRAS for thing in bpy.data.collections[name].objects),
        *(
            thing
            for thing in bpy.data.collections["winter"].objects
            if thing.name.startswith(("fir_sapling", "garden_gnome"))
        ),
    }
    return [
        thing
        for thing in bpy.context.scene.objects
        if thing.type in {"MESH", "CURVE", "FONT"} and thing not in left_out
    ]


def copied(thing: bpy.types.Object, graph: bpy.types.Depsgraph) -> bpy.types.Object:
    """Return a mesh of its own for a thing, in the place where it stands."""
    mesh = bpy.data.meshes.new_from_object(
        thing.evaluated_get(graph), preserve_all_data_layers=True, depsgraph=graph
    )
    mesh.transform(thing.matrix_world)
    if thing.matrix_world.determinant() < 0:
        mesh.flip_normals()
    for hidden in (".hide_vert", ".hide_edge", ".hide_poly"):
        if hidden in mesh.attributes:
            mesh.attributes.remove(mesh.attributes[hidden])
    if not mesh.uv_layers:
        mesh.uv_layers.new(name=SCAN)
    mesh.uv_layers[0].name = SCAN
    for spare in list(mesh.uv_layers)[1:]:
        mesh.uv_layers.remove(spare)
    copy = thing_of(f"live {thing.name}", mesh, None)
    _without_glass(copy)
    return copy


def _without_glass(thing: bpy.types.Object) -> None:
    """Take the panes out of a scan. The page would have to draw them in a layer of their own."""
    panes = [
        index
        for index, slot in enumerate(thing.material_slots)
        if slot.material and slot.material.name.split(".")[0].endswith("_glass")
    ]
    if not panes or len(panes) == len(thing.material_slots):
        return
    shape = bmesh.new()
    shape.from_mesh(thing.data)
    bmesh.ops.delete(
        shape,
        geom=[face for face in shape.faces if face.material_index in panes],
        context="FACES",
    )
    shape.to_mesh(thing.data)
    shape.free()


def reduced(thing: bpy.types.Object, kind: Kind) -> None:
    """Leave no more triangles than a thing of this kind needs."""
    if kind.thinned:
        _thin_out(thing.data, *kind.thinned)
    thing.data.calc_loop_triangles()
    now = len(thing.data.loop_triangles)
    if now <= kind.triangles:
        return
    fewer = thing.modifiers.new("fewer", "DECIMATE")
    fewer.ratio = kind.triangles / now
    fewer.use_collapse_triangulate = True
    _apply(thing)


def _thin_out(mesh: bpy.types.Mesh, wide: int, columns: int, rows: int) -> None:
    """Take most columns and rows out of a sheet, but never its edges."""
    fields = np.empty(len(mesh.loops), dtype=int)
    mesh.loops.foreach_get("vertex_index", fields)
    row, column = np.divmod(fields, wide + 1)
    places = np.empty((len(mesh.vertices), 2), dtype=np.float32)
    places[fields] = _uv_of(mesh, SCAN)
    points = np.empty(len(mesh.vertices) * 3, dtype=np.float32)
    mesh.vertices.foreach_get("co", points)
    across = np.arange(0, column.max() + 1, columns)
    down = np.arange(0, row.max() + 1, rows)
    kept = (down[:, None] * (wide + 1) + across[None, :]).ravel()
    first = (
        np.arange(len(down) - 1)[:, None] * len(across) + np.arange(len(across) - 1)
    ).ravel()
    faces = np.stack(
        (first, first + 1, first + len(across) + 1, first + len(across)), axis=1
    )
    mesh.clear_geometry()
    mesh.from_pydata(points.reshape(-1, 3)[kept], [], faces)
    layer = mesh.uv_layers.new(name=SCAN)
    layer.uv.foreach_set("vector", places[kept][faces.ravel()].ravel())
    mesh.shade_smooth()


def _apply(thing: bpy.types.Object) -> None:
    graph = bpy.context.evaluated_depsgraph_get()
    mesh = bpy.data.meshes.new_from_object(
        thing.evaluated_get(graph), preserve_all_data_layers=True, depsgraph=graph
    )
    thing.modifiers.clear()
    thing.data = mesh


def _surface(material: bpy.types.Material) -> bpy.types.ShaderNode | None:
    return next(
        (node for node in material.node_tree.nodes if node.type == "BSDF_PRINCIPLED"),
        None,
    )


def _middle(value: bpy.types.NodeSocket, otherwise: float) -> float:
    """Return the usual value of something that a picture or a noise varies."""
    if not value.is_linked:
        return value.default_value
    node = value.links[0].from_node
    if node.type != "MAP_RANGE":
        return otherwise
    return (
        node.inputs["To Min"].default_value + node.inputs["To Max"].default_value
    ) / 2


def note_finish(thing: bpy.types.Object) -> None:
    """Write down how dull and how metallic every face is, or the colour in which it shines."""
    finishes = []
    for slot in thing.material_slots:
        surface = slot.material and _surface(slot.material)
        light = slot.material and slot.material.node_tree.nodes.get("Emission")
        if light:
            finishes.append(tuple(light.inputs["Color"].default_value))
            continue
        finishes.append(
            (
                _middle(surface.inputs["Roughness"], 0.55),
                _middle(surface.inputs["Metallic"], 0.0),
                surface.inputs["Coat Weight"].default_value,
                1,
            )
            if surface
            else (1, 0, 0, 1)
        )
    mesh = thing.data
    for old in list(mesh.color_attributes):
        mesh.color_attributes.remove(old)
    finish = mesh.color_attributes.new("finish", "FLOAT_COLOR", "CORNER")
    slots = np.zeros(len(mesh.polygons), dtype=int)
    mesh.polygons.foreach_get("material_index", slots)
    corners = np.zeros(len(mesh.polygons), dtype=int)
    mesh.polygons.foreach_get("loop_total", corners)
    values = np.array(finishes or [(1, 0, 0, 1)], dtype=np.float32)
    finish.data.foreach_set("color", values[np.repeat(slots, corners)].ravel())
    mesh.color_attributes.active_color = finish


def select(things: Iterable[bpy.types.Object]) -> None:
    """Select these things and nothing else."""
    bpy.ops.object.select_all(action="DESELECT")
    for thing in things:
        thing.select_set(True)
        bpy.context.view_layer.objects.active = thing


def joined(name: str, things: list[bpy.types.Object]) -> bpy.types.Object:
    """Make one part out of several things."""
    select(things)
    if len(things) > 1:
        bpy.ops.object.join()
    part = bpy.context.view_layer.objects.active
    part.name = part.data.name = name
    colours = part.data.color_attributes
    colours.active_color_index = colours.render_color_index = colours.find("finish")
    return part


def unwrap(things: dict[bpy.types.Object, Kind]) -> None:
    """Give every face its place on the picture of the light and on that of the colours."""
    for thing in things:
        for layer in (PAINT, LIGHT):
            thing.data.uv_layers.new(name=layer)
        thing.data.uv_layers.active = thing.data.uv_layers[LIGHT]
    select(things)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.smart_project(
        angle_limit=math.radians(66), island_margin=0.0005, area_weight=0.0
    )
    bpy.context.scene.tool_settings.use_uv_select_sync = True
    bpy.ops.uv.average_islands_scale()
    bpy.ops.object.mode_set(mode="OBJECT")
    for thing in things:
        _write(thing, PAINT, _places(thing, LIGHT))
    pack(LIGHT, {thing: kind.light for thing, kind in things.items()}, 2)
    painted = {
        thing: kind.paint for thing, kind in things.items() if kind.part in PAINTED
    }
    pack(PAINT, painted, 3)
    for thing in things:
        if thing not in painted:
            _write(thing, PAINT, _places(thing, SCAN))
        places = _places(thing, LIGHT)
        places[:, 1] *= 1 - CELLS_HIGH
        _write(thing, LIGHT, places)


def _uv_of(mesh: bpy.types.Mesh, layer: str) -> np.ndarray:
    places = np.empty(len(mesh.loops) * 2, dtype=np.float32)
    mesh.uv_layers[layer].uv.foreach_get("vector", places)
    return places.reshape(-1, 2)


def _places(thing: bpy.types.Object, layer: str) -> np.ndarray:
    return _uv_of(thing.data, layer)


def _write(thing: bpy.types.Object, layer: str, places: np.ndarray) -> None:
    thing.data.uv_layers[layer].uv.foreach_set("vector", places.ravel())


THINNEST = 2.6
"""How many pixels a face gets at least across. One that hits none would stay black."""

FILLED = 0.55
"""The share of a picture that the faces fill, about."""


def pack(layer: str, sizes: dict[bpy.types.Object, float], gap: int) -> None:
    """Lay all faces beside each other on one picture, some of them larger than others."""
    for thing, size in sizes.items():
        _write(thing, layer, _places(thing, layer) * size)
        thing.data.uv_layers.active = thing.data.uv_layers[layer]
    pixel = math.sqrt(sum(_area(thing, layer) for thing in sizes) / FILLED) / SIDE
    for thing in sizes:
        _widen(thing, layer, THINNEST * pixel)
    select(sizes)
    bpy.ops.object.mode_set(mode="EDIT")
    bpy.ops.mesh.select_all(action="SELECT")
    bpy.ops.uv.pack_islands(
        margin_method="FRACTION", margin=gap / SIDE, shape_method="CONVEX"
    )
    bpy.ops.object.mode_set(mode="OBJECT")


def _area(thing: bpy.types.Object, layer: str) -> float:
    """Return how much of the picture the faces of a thing cover."""
    mesh = thing.data
    mesh.calc_loop_triangles()
    corners = np.empty(len(mesh.loop_triangles) * 3, dtype=int)
    mesh.loop_triangles.foreach_get("loops", corners)
    first, second, third = np.moveaxis(
        _places(thing, layer)[corners.reshape(-1, 3)], 1, 0
    )
    one, two = second - first, third - first
    return float(np.abs(one[:, 0] * two[:, 1] - one[:, 1] * two[:, 0]).sum() / 2)


def _widen(thing: bpy.types.Object, layer: str, least: float) -> None:
    """Stretch the islands of a thing that are thinner than ``least``, across their long side."""
    mesh = thing.data
    island_of = np.zeros(len(mesh.polygons), dtype=int)
    islands = mesh_linked_uv_islands(mesh)
    for number, faces in enumerate(islands):
        island_of[faces] = number
    corners = np.empty(len(mesh.polygons), dtype=int)
    mesh.polygons.foreach_get("loop_total", corners)
    island = np.repeat(island_of, corners)
    places = _places(thing, layer)
    count = np.maximum(np.bincount(island, minlength=len(islands)), 1)

    def mean(values: np.ndarray) -> np.ndarray:
        return (np.bincount(island, values, len(islands)) / count)[island]

    middle = np.stack((mean(places[:, 0]), mean(places[:, 1])), axis=1)
    x, y = (places - middle).T
    turn = 0.5 * np.arctan2(2 * mean(x * y), mean(x * x) - mean(y * y))
    cos, sin = np.cos(turn), np.sin(turn)

    def at_least(way: np.ndarray) -> np.ndarray:
        low, high = np.full(len(islands), np.inf), np.full(len(islands), -np.inf)
        np.minimum.at(low, island, way)
        np.maximum.at(high, island, way)
        wide = np.maximum(high - low, least * 1e-3)
        return way * np.maximum(1, least / wide)[island]

    along, across = at_least(x * cos + y * sin), at_least(y * cos - x * sin)
    places = middle + np.stack(
        (along * cos - across * sin, along * sin + across * cos), axis=1
    )
    _write(thing, layer, places.astype(np.float32))


def model(folder: Path, wish: argparse.Namespace) -> None:
    """Build the parts and write them down, with their colours."""
    bpy.ops.wm.open_mainfile(filepath=str(folder / "room.blend"))
    bpy.data.objects["wing"].rotation_euler.z = 0
    bpy.context.view_layer.update()
    graph = bpy.context.evaluated_depsgraph_get()
    kinds = {
        copied(thing, graph): kind_of(thing)
        for thing in things_of_the_model()
        if kind_of(thing).part
    }
    for thing in set(bpy.data.objects) - set(kinds):
        if thing.type != "LIGHT":
            bpy.data.objects.remove(thing)
    firs = [thing for thing, kind in kinds.items() if kind.part == "needles"]
    wood = needles(firs)
    kinds |= dict.fromkeys(wood, Kind("garden", 700, 0.4, 0.4))
    solid = [
        thing
        for thing, kind in kinds.items()
        if kind.part in SHADED and kind.part != "needles"
    ]
    for thing, kind in kinds.items():
        if thing in solid or kind.part in ("crystal", "lights", "report"):
            reduced(thing, kind)
    drop_unseen(
        [thing for thing in solid if kinds[thing].part in HIDDEN_AT_TIMES],
        [thing for thing in solid if kinds[thing].part in STANDS_IN_THE_WAY],
    )
    for thing in [thing for thing in kinds if not thing.data.polygons]:
        del kinds[thing]
        bpy.data.objects.remove(thing)
    for thing, kind in kinds.items():
        note_finish(thing)
        for slot in thing.material_slots if kind.lighter else ():
            slot.material["lighter"] = kind.lighter
    unwrap(
        {
            thing: kind
            for thing, kind in kinds.items()
            if kind.part in SHADED and kind.part != "needles"
        }
    )
    for part in dict.fromkeys(kind.part for kind in kinds.values()):
        joined(part, [thing for thing, kind in kinds.items() if kind.part == part])
    bpy.data.orphans_purge(do_recursive=True)
    bpy.ops.file.pack_all()
    bpy.ops.wm.save_as_mainfile(filepath=str(folder / "live.blend"))


def paint(folder: Path, _: argparse.Namespace) -> None:
    """Write the shapes of all parts, and their colours without any light."""
    bpy.ops.wm.open_mainfile(filepath=str(folder / "live.blend"))
    live = folder / "live"
    live.mkdir(exist_ok=True)
    parts = {thing.name: thing for thing in bpy.data.objects if thing.type == "MESH"}
    colours(live, parts)
    export(live / "room.glb", parts)
    film(live / "film.f32")
    shutil.copy(LOGO, live / "sticker.png")
    note_scene(live / "scene.json")


def source_of(material: bpy.types.Material, name: str) -> bpy.types.NodeSocket | None:
    """Return where the colour of a material comes from, or None if it is one plain colour."""
    surface = _surface(material)
    links = surface.inputs[name].links if surface else ()
    return links[0].from_socket if links else None


METAL_KEEPS = 0.3
"""How much of its colour a metal shows in soft light. The rest it only mirrors."""


def in_soft_light(material: bpy.types.Material) -> None:
    """Give a material the colour it has in soft light: metal gets darker, because it only mirrors, and cloth a little lighter."""
    surface = _surface(material)
    if not surface:
        return
    tree = material.node_tree
    if "seen as" in material:
        surface.inputs["Base Color"].default_value = (*material["seen as"], 1)
    left = tree.nodes.new("ShaderNodeMapRange")
    left.inputs["To Min"].default_value = 1
    left.inputs["To Max"].default_value = METAL_KEEPS
    metal = surface.inputs["Metallic"]
    left.inputs["Value"].default_value = metal.default_value
    for link in metal.links:
        tree.links.new(link.from_socket, left.inputs["Value"])
    darker = tree.nodes.new("ShaderNodeVectorMath")
    darker.operation = "SCALE"
    base = surface.inputs["Base Color"]
    darker.inputs["Vector"].default_value = base.default_value[:3]
    for link in base.links:
        tree.links.new(link.from_socket, darker.inputs["Vector"])
    tree.links.new(left.outputs["Result"], darker.inputs["Scale"])
    lighter = tree.nodes.new("ShaderNodeMix")
    lighter.data_type = "RGBA"
    lighter.inputs["Factor"].default_value = material.get("lighter", 0.0)
    tree.links.new(darker.outputs["Vector"], lighter.inputs["A"])
    lighter.inputs["B"].default_value = (0.7, 0.7, 0.72, 1)
    tree.links.new(lighter.outputs["Result"], base)


def only(
    material: bpy.types.Material, kind: str, name: str
) -> bpy.types.ShaderNode | None:
    """Replace the surface of a material with one that has nothing but the colour called ``name``."""
    surface = _surface(material)
    if not surface:
        return None
    tree = material.node_tree
    plain = tree.nodes.new(kind)
    value = surface.inputs[name].default_value
    plain.inputs["Color"].default_value = (
        value if hasattr(value, "__len__") else (value, value, value, 1)
    )
    source = source_of(material, name)
    if source:
        tree.links.new(source, plain.inputs["Color"])
    end = next(
        node
        for node in tree.nodes
        if node.type == "OUTPUT_MATERIAL" and node.is_active_output
    )
    for link in end.inputs["Displacement"].links:
        tree.links.remove(link)
    tree.links.new(plain.outputs[0], end.inputs["Surface"])
    return plain


def bake_into(
    image: bpy.types.Image, things: list[bpy.types.Object], **wish: object
) -> None:
    """Calculate a picture that is spread over the surface of these things."""
    for thing in things:
        for slot in thing.material_slots:
            nodes = slot.material.node_tree.nodes
            target = nodes.get("target") or nodes.new("ShaderNodeTexImage")
            target.name, target.image = "target", image
            nodes.active = target
    select(things)
    bpy.ops.object.bake(use_clear=False, **wish)


def picture(name: str, side: int, light: bool = False) -> bpy.types.Image:
    """Return an empty picture. That of the light can be brighter than white."""
    image = bpy.data.images.new(
        name, side, side, alpha=True, float_buffer=light, is_data=light
    )
    image.generated_color = (0, 0, 0, 0)
    return image


def pixels_of(image: bpy.types.Image) -> np.ndarray:
    """Return the pixels of a picture, the lowest row first."""
    pixels = np.empty(image.size[0] * image.size[1] * 4, dtype=np.float32)
    image.pixels.foreach_get(pixels)
    return pixels.reshape(image.size[1], image.size[0], 4)


def filled(pixels: np.ndarray) -> np.ndarray:
    """Spread the colours of the faces over the pixels between them.

    A picture that is black there darkens the edges of the faces as soon as the page
    draws it smaller or a picture format rounds it.
    """
    for _ in range(2):
        pixels = _grown(pixels)
    return _covered(pixels)


def _grown(pixels: np.ndarray) -> np.ndarray:
    """Give the pixels beside a face the colour of that face."""
    known = pixels[:, :, 3:] > 0
    total, weight = np.zeros_like(pixels[:, :, :3]), np.zeros_like(pixels[:, :, 3:])
    for down in (-1, 0, 1):
        for right in (-1, 0, 1):
            beside = np.roll(pixels, (down, right), (0, 1))
            total += beside[:, :, :3] * (beside[:, :, 3:] > 0)
            weight += beside[:, :, 3:] > 0
    colour = np.where(known, pixels[:, :, :3], total / np.maximum(weight, 1))
    return np.concatenate((colour, known | (weight > 0)), axis=2)


def _covered(pixels: np.ndarray) -> np.ndarray:
    known = pixels[:, :, 3:] > 0
    if known.all() or len(pixels) < 2:
        return pixels[:, :, :3]
    half = len(pixels) // 2
    blocks = (half, 2, half, 2, -1)
    weight = known.reshape(blocks).sum(axis=(1, 3))
    total = (pixels[:, :, :3] * known).reshape(blocks).sum(axis=(1, 3))
    smaller = np.concatenate((total / np.maximum(weight, 1), weight > 0), axis=2)
    around = _covered(smaller).repeat(2, axis=0).repeat(2, axis=1)
    return np.where(known, pixels[:, :, :3], around)


def clean(light: np.ndarray) -> np.ndarray:
    """Take the noise out of a picture of the light, as the film does with its frames."""
    side = len(light)
    noisy = bpy.data.images.new(
        "noisy", side, side, alpha=True, float_buffer=True, is_data=True
    )
    whole = np.ones((side, side, 4), dtype=np.float32)
    whole[:, :, :3] = light
    noisy.pixels.foreach_set(whole.ravel())
    noisy.update()
    laboratory = bpy.data.scenes.new("laboratory")
    tree = bpy.data.node_groups.new("clean", "CompositorNodeTree")
    tree.interface.new_socket("Image", in_out="OUTPUT", socket_type="NodeSocketColor")
    source = tree.nodes.new("CompositorNodeImage")
    source.image = noisy
    denoise = tree.nodes.new("CompositorNodeDenoise")
    tree.links.new(source.outputs["Image"], denoise.inputs["Image"])
    end = tree.nodes.new("NodeGroupOutput")
    tree.links.new(denoise.outputs["Image"], end.inputs[0])
    laboratory.compositing_node_group = tree
    laboratory.camera = bpy.data.objects.new("nobody", bpy.data.cameras.new("nobody"))
    render = laboratory.render
    render.engine = "BLENDER_WORKBENCH"
    render.resolution_x = render.resolution_y = side
    render.image_settings.file_format = "OPEN_EXR"
    render.image_settings.color_depth = "32"
    with tempfile.TemporaryDirectory() as folder:
        render.filepath = str(Path(folder) / "clean.exr")
        bpy.ops.render.render(write_still=True, scene=laboratory.name)
        result = bpy.data.images.load(render.filepath)
        result.colorspace_settings.name = "Non-Color"
        cleaned = pixels_of(result)[:, :, :3]
        bpy.data.images.remove(result)
    bpy.data.images.remove(noisy)
    bpy.data.scenes.remove(laboratory)
    return cleaned


def save(file: Path, pixels: np.ndarray) -> None:
    """Write a picture that stands upright, with or without see-through pixels."""
    high, wide, channels = pixels.shape
    image = bpy.data.images.new(file.stem, wide, high, alpha=channels == 4)
    whole = np.ones((high, wide, 4), dtype=np.float32)
    whole[:, :, :channels] = pixels
    image.pixels.foreach_set(whole.ravel())
    image.filepath_raw, image.file_format = str(file), "PNG"
    image.save()


def cycles(samples: int) -> None:
    """Set the renderer up for pictures on surfaces."""
    scene = bpy.context.scene
    scene.render.engine = "CYCLES"
    scene.render.bake.margin = 0
    scene.cycles.samples, scene.cycles.use_adaptive_sampling = samples, False
    scene.cycles.max_bounces = scene.cycles.diffuse_bounces = 6
    scene.cycles.sample_clamp_indirect = 6


def colours(folder: Path, parts: dict[str, bpy.types.Object]) -> None:
    """Write the colours of all parts, without any light."""
    cycles(16)
    tiles = {
        name: next(
            slot.material
            for slot in parts[name].material_slots
            if slot.material.name.startswith(tile.material)
        )
        for name, tile in TILES.items()
    }
    alphas = {
        name: tile_of(tiles[name], tile.side, "Alpha")
        for name, tile in TILES.items()
        if tile.cut_out
    }
    for name, tile in TILES.items():
        colours = tile_of(tiles[name], tile.side, "Base Color")
        if name in alphas:
            colours[:, :, 3] = alphas[name][:, :, 0]
            save(folder / f"{name}.png", colours)
        else:
            save(folder / f"{name}.png", colours[:, :, :3])
    painted = [parts[name] for name in PAINTED]
    for material in {slot.material for part in painted for slot in part.material_slots}:
        in_soft_light(material)
        only(material, "ShaderNodeEmission", "Base Color")
    for part in painted:
        part.data.uv_layers.active = part.data.uv_layers[PAINT]
    image = picture("paint", SIDE)
    bake_into(image, painted, type="EMIT", margin=0)
    save(folder / "paint.png", filled(pixels_of(image)))


def tile_of(material: bpy.types.Material, side: int, name: str) -> np.ndarray:
    """Return one colour of a material as a picture that repeats."""
    copy = material.copy()
    only(copy, "ShaderNodeEmission", name)
    mesh = bpy.data.meshes.new("tile")
    mesh.from_pydata([(0, 0, 9), (1, 0, 9), (1, 1, 9), (0, 1, 9)], [], [(0, 1, 2, 3)])
    mesh.uv_layers.new(name=SCAN).uv.foreach_set("vector", (0, 0, 1, 0, 1, 1, 0, 1))
    tile = thing_of("tile", mesh, copy)
    image = picture("tile", side)
    if name == "Alpha":
        image.colorspace_settings.name = "Non-Color"
    bake_into(image, [tile], type="EMIT", margin=0)
    bpy.data.objects.remove(tile)
    return pixels_of(image)


def export(file: Path, parts: dict[str, bpy.types.Object]) -> None:
    """Write the shapes of the parts, without materials or pictures."""
    for name, part in parts.items():
        layers = part.data.uv_layers
        if name == "needles":
            _write(part, LIGHT, _middles_of_cells(part))
        if PAINT in layers:
            layers.remove(layers[SCAN])
        part.data.materials.clear()
    select(parts.values())
    bpy.ops.export_scene.gltf(
        filepath=str(file),
        export_format="GLB",
        use_selection=True,
        export_yup=True,
        export_normals=True,
        export_texcoords=True,
        export_vertex_color="ACTIVE",
        export_all_vertex_colors=False,
        export_active_vertex_color_when_no_material=True,
        export_materials="NONE",
        export_animations=False,
        export_skins=False,
        export_morph=False,
        export_lights=False,
        export_cameras=False,
    )


def _middles_of_cells(part: bpy.types.Object) -> np.ndarray:
    """Let a whole twig read its light in the middle of its cell, where no neighbour shines in."""
    middles = np.empty(len(part.data.loops) * 3, dtype=np.float32)
    part.data.attributes["cell middle"].data.foreach_get("vector", middles)
    return middles.reshape(-1, 3)[:, :2]


LOGO = Path(__file__).parents[2] / "assets/logo.png"

FILM_STEPS = 32
FILM_REACH = (-11.0, 4.0)
"""The darkest and the brightest light on the film, as powers of two."""


def film(file: Path) -> None:
    """Write down which colour on the screen every light becomes, like the film of ``film.py``."""
    colours = PyOpenColorIO.Config.CreateFromFile(
        str(
            Path(bpy.utils.resource_path("LOCAL"))
            / "datafiles/colormanagement/config.ocio"
        )
    )
    develop = PyOpenColorIO.LegacyViewingPipeline()
    develop.setDisplayViewTransform(
        PyOpenColorIO.DisplayViewTransform(
            src="Linear Rec.709", display="sRGB", view="AgX"
        )
    )
    develop.setLooksOverrideEnabled(True)
    develop.setLooksOverride(f"AgX - {CONTRAST}")
    processor = develop.getProcessor(
        colours, colours.getCurrentContext()
    ).getDefaultCPUProcessor()
    steps = 2 ** (np.linspace(*FILM_REACH, FILM_STEPS) + shots["start"].exposure)
    blue, green, red = np.meshgrid(steps, steps, steps, indexing="ij")
    table = np.stack((red, green, blue), axis=-1).reshape(-1, 3).astype(np.float32)
    processor.apply(PyOpenColorIO.PackedImageDesc(table, len(table), 1, 3))
    table.astype("<f4").tofile(file)


def _middle_of(thing: bpy.types.Object) -> Vector:
    corners = [vertex.co for vertex in thing.data.vertices]
    return sum(corners, Vector()) / len(corners)


def note_scene(file: Path) -> None:
    """Write down where the camera stands and what the lamps do in every state."""
    view = vars(FROM_THE_FRONT_LEFT)
    left, right, low, top = room.WINDOW
    notes = {
        "camera": {name: view[name] for name in ("at", "aim", "lens", "aside")},
        "window": {"left": left, "right": right, "low": low, "top": top},
        "hinge": room.HINGE,
        "lantern": tuple(_middle_of(bpy.data.objects["lantern"])),
        "lamp": room.LAMP,
        "radiator": {
            "left": devices.RADIATOR[0],
            "right": devices.RADIATOR[1],
            "low": devices.RADIATOR_HEIGHT[0],
            "top": devices.RADIATOR_HEIGHT[1],
            "front": devices.RADIATOR_DEPTH[0],
        },
        "wall": room.WALL,
        "right": room.RIGHT,
        "base": diorama.BASE_ENDS,
        "eye": MIRRORED_FROM,
        "sensor": room.SENSOR,
        "hub": room.HUB,
        "tablet": room.TABLET,
        "contact": room.CONTACT,
        "crystal": CRYSTAL,
        "valve": devices.VALVE,
        "film": {"steps": FILM_STEPS, "reach": FILM_REACH},
        "states": {name: vars(state) for name, state in STATES.items()},
    }
    file.write_text(json.dumps(notes, indent=2))


def light(folder: Path, wish: argparse.Namespace) -> None:
    """Calculate the light of single lamps on every surface."""
    bpy.ops.wm.open_mainfile(filepath=str(folder / "live.blend"))
    cycles(wish.samples)
    bpy.data.worlds["winter"].node_tree.nodes["Background"].inputs[
        "Strength"
    ].default_value = 0
    bpy.data.objects["sun"].light_linking.receiver_collection = None
    parts = {name: bpy.data.objects[name] for name in SHADED}
    leave_dark(bpy.data.objects["sky"], parts["bricks"])
    leave_dark(
        bpy.data.objects["rainbow"], parts["window"], parts["wing"], parts["cloth"]
    )
    _dull(parts)
    for name in CLEAR:
        bpy.data.objects[name].hide_render = True
    for part in parts.values():
        part.data.uv_layers.active = part.data.uv_layers[LIGHT]
    for name in wish.lamps:
        light_up(LAMPS[name])
        bpy.data.objects["lantern"].hide_render = name != "evening"
        summer = LAMPS[name].summer
        image = picture(name, wish.side, light=True)
        _put_in_season(not summer)
        _light_into(image, [parts["snow" if summer else "grass"]])
        _put_in_season(summer)
        _light_into(image, [part for part in parts.values() if not part.hide_render])
        backs = picture(f"{name} backs", wish.side, light=True)
        thin = [parts[part] for part in TWO_SIDED]
        for part in thin:
            part.data.flip_normals()
        _light_into(backs, thin)
        for part in thin:
            part.data.flip_normals()
        pixels = np.maximum(pixels_of(image), pixels_of(backs))
        light = filled(pixels)
        if name not in SHARP:
            light = clean(light)
        light.astype("<f4").tofile(folder / "live" / f"light-{name}.f32")


CLEAR = ("scenery", "glass", "wing glass", "screen", "crystal", "lights", "report")
"""The parts that throw no shadow, because they are clear, shine themselves or stand far away."""

TWO_SIDED = ("cloth", "leaves")
"""The parts of one sheet that somebody sees from both sides. They get the light of the brighter one."""


SHARP = ("rainbow",)
"""The lamps without noise, whose fine spots must not be smoothed."""


def _put_in_season(summer: bool) -> None:
    """Lay snow or grass in the garden."""
    bpy.data.objects["snow"].hide_render = summer
    bpy.data.objects["grass"].hide_render = not summer


def _light_into(image: bpy.types.Image, things: list[bpy.types.Object]) -> None:
    bake_into(
        image, things, type="DIFFUSE", pass_filter={"DIRECT", "INDIRECT"}, margin=0
    )


TRANSLUCENT = {"shade": 0.5, "cloth": 0.35}


def _dull(parts: dict[str, bpy.types.Object]) -> None:
    """Take everything but colour and relief from the surfaces. The page adds what shines."""
    for name, part in parts.items():
        for slot in part.material_slots:
            surface = _surface(slot.material)
            dull = only(slot.material, "ShaderNodeBsdfDiffuse", "Base Color")
            if not dull:
                continue
            links = slot.material.node_tree.links
            for link in surface.inputs["Normal"].links:
                links.new(link.from_socket, dull.inputs["Normal"])
            if name in TRANSLUCENT:
                _let_through(slot.material, dull, TRANSLUCENT[name])


def _let_through(
    material: bpy.types.Material, front: bpy.types.ShaderNode, share: float
) -> None:
    nodes, links = material.node_tree.nodes, material.node_tree.links
    behind = nodes.new("ShaderNodeBsdfTranslucent")
    behind.inputs["Color"].default_value = front.inputs["Color"].default_value
    for link in front.inputs["Color"].links:
        links.new(link.from_socket, behind.inputs["Color"])
    both = nodes.new("ShaderNodeMixShader")
    both.inputs["Fac"].default_value = share
    end = front.outputs[0].links[0].to_socket
    links.new(front.outputs[0], both.inputs[1])
    links.new(behind.outputs[0], both.inputs[2])
    links.new(both.outputs[0], end)


MIRRORED_FROM = (0.35, 1.3, 1.15)
"""The point in the middle of the room from which the mirrors on the page see it."""

MIRROR_WIDE = 512


def mirror(folder: Path, wish: argparse.Namespace) -> None:
    """Render the whole room around its middle, once for every lamp. Shining things on the page mirror these pictures."""
    bpy.ops.wm.open_mainfile(filepath=str(folder / "live.blend"))
    cycles(wish.samples)
    scene, data = bpy.context.scene, bpy.data
    data.worlds["winter"].node_tree.nodes["Background"].inputs[
        "Strength"
    ].default_value = 0
    camera = data.objects.new("eye", data.cameras.new("eye"))
    scene.collection.objects.link(camera)
    camera.location = MIRRORED_FROM
    camera.rotation_euler = (math.pi / 2, 0, 0)
    camera.data.type, camera.data.panorama_type = "PANO", "EQUIRECTANGULAR"
    scene.camera = camera
    render = scene.render
    render.resolution_x, render.resolution_y = MIRROR_WIDE, MIRROR_WIDE // 2
    render.resolution_percentage = 100
    render.image_settings.file_format = "OPEN_EXR"
    render.image_settings.color_depth = "32"
    scene.cycles.use_denoising, scene.cycles.denoiser = True, "OPENIMAGEDENOISE"
    leave_dark(
        data.objects["rainbow"],
        *(data.objects[part] for part in ("window", "wing", "cloth")),
    )
    data.objects["crystal"].hide_render = True
    for name in wish.lamps:
        light_up(LAMPS[name])
        summer = LAMPS[name].summer
        _put_in_season(summer)
        data.objects["lantern"].hide_render = name != "evening"
        data.objects["scenery"].hide_render = name != "evening"
        data.objects["screen"].hide_render = name != "evening"
        file = folder / "live" / f"mirror-{name}.exr"
        render.filepath = str(file)
        bpy.ops.render.render(write_still=True)
        picture_of_it = data.images.load(str(file))
        picture_of_it.colorspace_settings.name = "Non-Color"
        pixels = pixels_of(picture_of_it)[:, :, :3]
        pixels.astype("<f4").tofile(folder / "live" / f"mirror-{name}.f32")


tasks: dict[str, Callable[[Path, argparse.Namespace], None]] = {
    "model": model,
    "paint": paint,
    "light": light,
    "mirror": mirror,
}
wish = arguments()
tasks[wish.task](wish.folder, wish)
