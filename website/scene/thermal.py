"""The model as a thermal camera sees it: every place shines in the colour of its warmth."""

import bpy
import devices
from formulas import Box, Socket, Sums
from materials import css
import room
from room import OUTSIDE, WALL

COLOURS = (
    (0.0, "#05020f"),
    (0.14, "#1a0b4a"),
    (0.32, "#5b1a86"),
    (0.5, "#c22d5b"),
    (0.68, "#f2701d"),
    (0.86, "#ffcf4a"),
    (1.0, "#fff9e0"),
)
"""The scale of the camera, from cold to hot."""

USUAL = 0.36
"""How warm a wall inside is, as a share of the scale."""

_LEFT, _RIGHT = devices.RADIATOR
_FRONT, _BACK = devices.RADIATOR_DEPTH
_START, _END, _LOW, _TOP = room.WINDOW
_LAMP = room.LAMP

WARMER: tuple[tuple[Box, float, float], ...] = (
    (((_LEFT - 0.14, _FRONT - 0.08, 0.13), (_RIGHT, _BACK, 0.74)), 0.60, 0.10),
    (((_LEFT, 3.05, 0.74), (_RIGHT, WALL, 2.5)), 0.14, 0.32),
    (((_LEFT, 2.6, 0.0), (_RIGHT, WALL, 0.05)), 0.10, 0.45),
    (
        (
            (_LAMP[0] - 0.15, _LAMP[1] - 0.15, 1.28),
            (_LAMP[0] + 0.15, _LAMP[1] + 0.15, 1.56),
        ),
        0.42,
        0.07,
    ),
)
"""Places that give off heat: the box, how much warmer, and how far it reaches in metres."""

COLDER: tuple[tuple[Box, float, float], ...] = (
    (((_START, WALL + 0.03, _LOW), (_END, OUTSIDE, _TOP)), 0.26, 0.06),
    (((0.42, WALL - 0.12, 0.8), (0.66, WALL, _TOP + 0.05)), 0.24, 0.12),
    (((0.5, 2.75, 0.0), (0.95, WALL, 0.9)), 0.20, 0.30),
    (((room.RIGHT - 0.03, WALL - 0.03, 0.0), (room.RIGHT, WALL, 2.7)), 0.12, 0.16),
)
"""Places that lose heat. The second and third are the draught at the edge of the window."""


def camera_film() -> bpy.types.Material:
    """Return the one material that the whole scene wears in a thermal picture."""
    material = bpy.data.materials.new("thermal")
    tree = material.node_tree
    nodes, links = tree.nodes, tree.links
    sums = Sums(tree)
    seen = nodes.new("ShaderNodeNewGeometry")
    place = seen.outputs["Position"]
    warmth: Socket | float = USUAL
    for box, more, reach in WARMER:
        warmth = sums.math(
            "ADD", warmth, sums.math("MULTIPLY", sums.near(place, box, reach), more)
        )
    for box, less, reach in COLDER:
        warmth = sums.math(
            "SUBTRACT",
            warmth,
            sums.math("MULTIPLY", sums.near(place, box, reach), less),
        )
    uneven = nodes.new("ShaderNodeTexNoise")
    uneven.inputs["Scale"].default_value = 2.6
    uneven.inputs["Detail"].default_value = 3
    links.new(place, uneven.inputs["Vector"])
    warmth = sums.math(
        "ADD",
        warmth,
        sums.math("MULTIPLY", sums.math("SUBTRACT", uneven.outputs["Fac"], 0.5), 0.12),
    )
    apart = nodes.new("ShaderNodeSeparateXYZ")
    links.new(place, apart.inputs["Vector"])
    outside = sums.math("GREATER_THAN", apart.outputs["Y"], OUTSIDE - 0.02)
    below = sums.math("LESS_THAN", apart.outputs["Z"], -0.02)
    cold = sums.math("MAXIMUM", outside, below)
    warmth = sums.math(
        "MULTIPLY",
        warmth,
        sums.math("SUBTRACT", 1.0, sums.math("MULTIPLY", cold, 0.86)),
    )
    scale = nodes.new("ShaderNodeValToRGB")
    ramp = scale.color_ramp
    while len(ramp.elements) < len(COLOURS):
        ramp.elements.new(0.5)
    for element, (at, colour) in zip(ramp.elements, COLOURS, strict=True):
        element.position, element.color = at, (*css(colour), 1)
    links.new(warmth, scale.inputs["Fac"])
    towards = sums.vector(
        "DOT_PRODUCT", seen.outputs["Normal"], seen.outputs["Incoming"]
    )
    shape = sums.math(
        "ADD", 0.5, sums.math("MULTIPLY", sums.math("ABSOLUTE", towards), 0.5)
    )
    in_the_studio = sums.math("GREATER_THAN", apart.outputs["Z"], -0.495)
    light = nodes.new("ShaderNodeEmission")
    links.new(scale.outputs["Color"], light.inputs["Color"])
    links.new(sums.math("MULTIPLY", shape, in_the_studio), light.inputs["Strength"])
    links.new(light.outputs["Emission"], nodes["Material Output"].inputs["Surface"])
    material.use_fake_user = True
    return material
