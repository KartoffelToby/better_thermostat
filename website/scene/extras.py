"""Things that only a single picture shows: a second radiator, an air conditioner, a clock and two signs.

Each is a collection of its own that stays hidden, until a picture of
``shots.DETAILS`` names it. Neither the film nor the live model has them.
"""

from collections.abc import Callable
import math

import bpy
import devices
from heat import Stream, flowing, turn_on
from materials import plain, shining
from mathutils import Matrix
import room
from shapes import Point, block, tube, words

ASIDE = -1.72
"""How far the second radiator stands to the left of the first one."""

COOLER: Point = (1.86, room.WALL, 2.3)
"""The middle of the air conditioner, on the wall."""

CLOCK: Point = (room.TABLET[0] - 0.24, room.TABLET[1] - 0.03, room.TABLET[2])
"""The place under the clock, on the sideboard beside the display."""

UPRIGHT = devices.FACING_THE_ROOM


def second_radiator() -> None:
    """Put the same radiator with its thermostat once more beside the first one."""
    there = ("radiator", "grille", "fin", "bracket", "led")
    first = [
        thing
        for thing in bpy.data.objects
        if thing.name.startswith(there)
        or thing.name == "valve 21"
        or thing.users_collection[0].name == "whole"
    ]
    for thing in first:
        copy = thing.copy()
        copy.parent = None
        copy.matrix_world = Matrix.Translation((ASIDE, 0, 0)) @ thing.matrix_world
        copy.hide_render = False
        bpy.context.scene.collection.objects.link(copy)


def air_conditioner() -> None:
    """Hang an air conditioner on the wall, with its flap open."""
    x, y, z = COOLER
    white = plain("cooler case", "#f2f1ed", 0.28, coat=0.2, soft=0.002)
    dark = plain("cooler slot", "#17191b", 0.6)
    block("cooler case", (0.82, 0.19, 0.27), (x, y - 0.1, z), white, 0.035, 8)
    block("cooler seam", (0.8, 0.004, 0.003), (x, y - 0.194, z - 0.035), dark, 0)
    block("cooler slot", (0.72, 0.09, 0.03), (x, y - 0.135, z - 0.126), dark, 0.004)
    flap = block("cooler flap", (0.72, 0.075, 0.006), (0, 0, 0), white, 0.0025)
    flap.matrix_world = Matrix.Translation((x, y - 0.205, z - 0.15)) @ Matrix.Rotation(
        math.radians(38), 4, "X"
    )
    for index in range(9):
        block(
            "cooler blade",
            (0.004, 0.05, 0.024),
            (x - 0.32 + 0.08 * index, y - 0.155, z - 0.128),
            white,
            0.001,
        )
    sides, flap_at = (x - 0.36, x + 0.36), z - 0.15
    stream = Stream(
        sides,
        starts=flap_at + 0.04,
        full=flap_at,
        ceases=z - 1.2,
        streaks_cease=z - 0.95,
        colours=("#3f86ff", "#bfe2ff"),
        bends=0.0,
    )

    def falling(u: float, v: float) -> Point:
        deep = 1.1 * v
        away = 0.17 + 0.3 * math.sqrt(v)
        return sides[0] + (sides[1] - sides[0]) * u, y - away, flap_at + 0.03 - deep

    flowing("cold air", stream, falling)
    turn_on("cold air", 1.0, 3.0)
    words(
        "cooler number",
        "24",
        0.042,
        (x + 0.3, y - 0.1965, z + 0.03),
        UPRIGHT,
        shining("cooler light", "#bfe4ff", 3.2),
        devices.FONT,
    )


def clock() -> None:
    """Set up a small wooden clock that shows when the heating starts."""
    x, y, z = CLOCK
    wood = plain("clock case", "#8a5a34", 0.55, grain=0.00006, grain_size=260)
    black = plain("clock glass", "#050506", 0.08, coat=1)
    turn = Matrix.Translation((x, y, z + 0.036)) @ Matrix.Rotation(
        math.radians(12), 4, "Z"
    )
    parts = [
        block("clock case", (0.15, 0.055, 0.072), (0, 0, 0), wood, 0.008, 6),
        block("clock glass", (0.134, 0.002, 0.056), (0, -0.0272, 0), black, 0.0008),
        words(
            "clock time",
            "06:30",
            0.042,
            (0, -0.0286, 0),
            UPRIGHT,
            shining("clock light", "#ffd9a0", 4.0),
            devices.FONT,
        ),
    ]
    for part in parts:
        part.matrix_world = turn @ part.matrix_world


def lock() -> None:
    """Show a lock on the thermostat, where the number usually stands."""
    light = bpy.data.materials["digits"]
    x, y, z = devices.VALVE[0], devices.VALVE[1] - 0.1327, devices.VALVE[2]
    block("lock body", (0.0125, 0.0004, 0.0098), (x, y, z - 0.0034), light, 0.0001)
    steps = [math.pi * index / 24 for index in range(25)]
    bow = [
        (x + 0.0041 * math.cos(turn), y, z + 0.0046 + 0.0041 * math.sin(turn))
        for turn in steps
    ]
    line = [(x + 0.0041, y, z + 0.001), *bow, (x - 0.0041, y, z + 0.001)]
    tube("lock bow", line, 0.0008, light, sides=4)


def empty_battery() -> None:
    """Show an empty battery on the room sensor, where the number usually stands."""
    ink = bpy.data.materials["ink"]
    high, front = 0.0275 + 0.0035, -0.00705
    wide, tall, thick = 0.02, 0.0098, 0.0012

    def bar(size: tuple[float, float], x: float, z: float) -> bpy.types.Object:
        at = (x - 0.001, front, high + z)
        return block("battery", (size[0], 0.0003, size[1]), at, ink, 0.0001, 2)

    parts = [
        bar((wide, thick), 0, (tall - thick) / 2),
        bar((wide, thick), 0, (thick - tall) / 2),
        bar((thick, tall), (thick - wide) / 2, 0),
        bar((thick, tall), (wide - thick) / 2, 0),
        bar((thick, tall * 0.46), (wide + thick * 1.6) / 2, 0),
        bar((0.0016, tall - 4 * thick), thick * 2.4 - wide / 2, 0),
    ]
    for part in parts:
        part.parent = bpy.data.objects["sensor"]


EXTRAS: dict[str, Callable[[], None]] = {
    "second radiator": second_radiator,
    "air conditioner": air_conditioner,
    "clock": clock,
    "lock": lock,
    "empty battery": empty_battery,
}


def show(names: tuple[str, ...]) -> None:
    """Bring these things into the picture and hide the others.

    Parameters
    ----------
    names : tuple[str, ...]
        Keys of ``EXTRAS``.
    """
    for name in EXTRAS:
        bpy.data.collections[name].hide_render = name not in names
    for thing in bpy.data.objects:
        if thing.name.startswith(("curtain", "pachira", "mid_century", "dining_chair")):
            thing.hide_render = "second radiator" in names
