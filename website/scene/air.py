"""What floats through the room: snow, warm specks of dust and the signal between the devices."""

from collections.abc import Callable
import math
import random

import bmesh
import bpy
import devices
from materials import plain, shining
from mathutils import Vector
import room
from shapes import Point, thing_of, tube

FLAKES_OUTSIDE = 900
FLAKES_INSIDE = 260
SPECKS = 700

Path3 = Callable[[float], Vector]


def _balls(
    name: str,
    count: int,
    sizes: tuple[float, float],
    materials: list[bpy.types.Material],
    seed: int,
) -> list[bpy.types.Object]:
    chance = random.Random(seed)
    meshes = []
    for material in materials:
        shape = bmesh.new()
        bmesh.ops.create_icosphere(shape, subdivisions=2, radius=1)
        for vertex in shape.verts:
            vertex.co *= chance.uniform(0.7, 1.15)
        mesh = bpy.data.meshes.new(name)
        shape.to_mesh(mesh)
        shape.free()
        mesh.shade_smooth()
        mesh.materials.append(material)
        meshes.append(mesh)
    things = []
    for index in range(count):
        thing = thing_of(f"{name} {index:03}", meshes[index % len(meshes)], None)
        thing.scale = (chance.uniform(*sizes),) * 3
        things.append(thing)
    return things


def _named(name: str) -> list[bpy.types.Object]:
    return sorted(
        (thing for thing in bpy.data.objects if thing.name.startswith(f"{name} ")),
        key=lambda thing: thing.name,
    )


def build() -> None:
    """Put flakes, specks and the line of the signal into the scene."""
    snow = plain("flake", "#f4f8ff", 0.6)
    snow.node_tree.nodes["Principled BSDF"].inputs["Emission Color"].default_value = (
        0.55,
        0.75,
        1,
        1,
    )
    snow.node_tree.nodes["Principled BSDF"].inputs[
        "Emission Strength"
    ].default_value = 0.12
    _balls("flake", FLAKES_OUTSIDE, (0.0022, 0.0055), [snow], 1)
    _balls("blown", FLAKES_INSIDE, (0.0011, 0.0032), [snow], 2)
    warm = [
        shining(f"speck {index}", colour, 3.2)
        for index, colour in enumerate(("#ff5a0a", "#ff7a1c", "#ffa033"))
    ]
    for speck in _balls("mote", SPECKS, (0.0005, 0.0017), warm, 3):
        speck.visible_diffuse = speck.visible_glossy = speck.visible_shadow = False
    line = shining("signal", "#ff8a26", 5)
    for name, points in {
        "sensor": _arc(_above(room.SENSOR, 0.06), _above(room.HUB, 0.05), 0.34),
        "contact": _arc(_above(room.CONTACT, 0.05), _above(room.HUB, 0.05), 0.3),
        "hub": _arc(
            _above(room.HUB, 0.05),
            Vector(devices.VALVE) + Vector((0, -0.08, 0.035)),
            0.3,
        ),
    }.items():
        wire = tube(
            f"signal {name}", [tuple(point) for point in points], 0.0013, line, sides=3
        )
        wire.visible_diffuse = wire.visible_shadow = False


def _above(place: Point, high: float) -> Vector:
    return Vector(place) + Vector((0, -0.02, high))


def _arc(start: Vector, end: Vector, high: float) -> list[Vector]:
    points = []
    for step in range(121):
        share = step / 120
        lift = 4 * share * (1 - share)
        points.append(start.lerp(end, share) + Vector((0, -0.16 * lift, high * lift)))
    return points


def let_it_snow(time: float, in_the_garden: bool = False) -> None:
    """Move the snow outside.

    Parameters
    ----------
    time : float
        Seconds of the fall.
    in_the_garden : bool
        Lets it fall on the strip of garden behind the model only.
    """
    for index, flake in enumerate(_named("flake")):
        chance = random.Random(index)
        away = 0.15 + 7 * chance.random() ** 1.7
        wide = 1.6 + away * 1.1
        speed = chance.uniform(0.45, 0.8)
        high = 4.2
        z = (chance.uniform(0, high) - speed * time) % high
        swing = 0.05 * math.sin(1.3 * time + 6 * chance.random())
        x = chance.uniform(-wide, wide) + swing + 0.12 * time
        flake.location = (x, room.OUTSIDE + away, z)
        if in_the_garden:
            flake.location = _over_the_garden(x, away, z)


def _over_the_garden(x: float, away: float, z: float) -> Point:
    return -2.7 + (x * 1.7) % 5.9, room.OUTSIDE + 0.1 + (away * 2.3) % 1.25, z * 0.7


def blow_in(time: float, strength: float) -> None:
    """Move the flakes that come in through the open window.

    Parameters
    ----------
    time : float
        Seconds of the draught.
    strength : float
        0 hides them, 1 is a full draught.
    """
    left, right, low, top = room.WINDOW
    middle = (left + right) / 2
    for index, flake in enumerate(_named("blown")):
        chance = random.Random(index)
        flake.hide_render = index >= strength * FLAKES_INSIDE
        share = (chance.random() + time * chance.uniform(0.10, 0.2)) % 1.0
        start = Vector(
            (
                chance.uniform(middle, right - 0.1),
                3.72,
                chance.uniform(low + 0.08, top - 0.1),
            )
        )
        curl = (
            Vector(
                (
                    math.sin(5 * share + 6 * chance.random()),
                    0,
                    math.cos(4 * share + 6 * chance.random()),
                )
            )
            * 0.12
            * share
        )
        flake.location = (
            start
            + Vector(
                (
                    -0.55 * share + chance.uniform(-0.3, 0.3) * share,
                    -2.0 * share,
                    -1.1 * share**1.6,
                )
            )
            + curl
        )


def warm_air(time: float, reach: float, strength: float, larger: float = 1.0) -> None:
    """Move the glowing specks along the way of the warm air.

    Parameters
    ----------
    time : float
        Seconds of the drift.
    reach : float
        0 keeps them above the radiator, 1 lets them travel to the sofa.
    strength : float
        How many there are, from 0 to 1.
    larger : float
        How much larger they are drawn, for a view from far away.
    """
    left, right = devices.RADIATOR
    for index, speck in enumerate(_named("mote")):
        chance = random.Random(index)
        speck.hide_render = index >= strength * SPECKS
        if speck.hide_render:
            continue
        share = (chance.random() + time * chance.uniform(0.025, 0.05)) % 1.0
        start = Vector(
            (chance.uniform(left - 0.05, right), 3.39 - 0.05 * chance.random(), 0.7)
        )
        spread = Vector(
            (chance.gauss(0, 0.42), chance.gauss(0, 0.45), chance.gauss(0, 0.26))
        )
        near = (
            start
            + Vector((0.05 * math.sin(7 * share + index), -0.32 * share, 0.95 * share))
            + spread * share * 0.4
        )
        if index % 6 == 0:
            beside = Vector(
                (
                    -0.66 + chance.gauss(0, 0.13),
                    3.33 + chance.gauss(0, 0.05),
                    0.56 + 0.42 * share,
                )
            )
            near = beside + Vector((0.012 * math.sin(9 * share + index), 0, 0))
        far = _to_the_sofa(start, share) + spread * min(1.0, 2.5 * share)
        speck.location = near.lerp(far, reach)
        speck.scale = (chance.uniform(0.0005, 0.0017) * (1 + 1.4 * reach) * larger,) * 3


def _to_the_sofa(start: Vector, share: float) -> Vector:
    stations = [
        start,
        start + Vector((0.2, -0.3, 1.1)),
        Vector((0.8, 2.4, 2.0)),
        Vector((1.8, 1.6, 1.65)),
        Vector((2.1, 0.9, 0.9)),
        Vector((0.9, 0.5, 0.4)),
    ]
    place = share * (len(stations) - 1)
    index = min(int(place), len(stations) - 2)
    part = place - index
    return stations[index].lerp(stations[index + 1], part * part * (3 - 2 * part))


def send_signal(share: float) -> None:
    """Draw the lines from both sensors to the small computer, and on to the valve.

    Parameters
    ----------
    share : float
        0 hides them. At 0.5 they reach the computer, at 1 the valve.
    """
    for name, start in (("sensor", 0.0), ("contact", 0.0), ("hub", 0.5)):
        part = min(1.0, max(0.0, (share - start) * 2))
        wire = bpy.data.objects[f"signal {name}"]
        wire.hide_render = part <= 0
        wire.data.bevel_factor_end = max(0.001, part)
