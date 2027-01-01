"""What shows that the radiator heats: it glows, and the hot air over it shimmers.

A real radiator does neither. The air over it bends the light far less, and
nobody would notice it in the model. So both are drawn on purpose, and only the
camera sees them: they light nothing and throw no shadow. The live model does
the same in ``src/diorama/heat.ts``.
"""

from collections.abc import Callable
from dataclasses import dataclass

import bpy
import devices
from formulas import Socket, Sums
from materials import css
from shapes import Point, grid

_LEFT, _RIGHT = devices.RADIATOR
_LOW, _TOP = devices.RADIATOR_HEIGHT

AWAY = 0.022
"""How far the sheet of hot air stands in front of the radiator, in metres."""

CEASES = 2.3
"""The height at which the hot air has cooled down."""

WARM, HOT = "#ff4400", "#ff8a18"
"""The colours of the radiator and the air, below and above."""

HEATED = "#dc4a08"
"""The colour that the paint of the radiator takes on."""


@dataclass(frozen=True)
class Stream:
    """Air that flows up or down. All places are heights in metres."""

    sides: tuple[float, float]
    """Where it starts and ends from left to right."""
    starts: float
    full: float
    """Where it is strongest, close to its start."""
    ceases: float
    streaks_cease: float
    """Its bright streaks fade earlier than the shimmer."""
    colours: tuple[str, str]
    """The colour of the streaks at their end and at their start."""
    bends: float = 0.95
    """How much it bends what stands behind it."""


HOT_AIR = Stream((_LEFT - 0.05, _RIGHT + 0.05), 0.1, _TOP, CEASES, 1.45, (WARM, HOT))


def build(lacquer: bpy.types.Material) -> None:
    """Make the radiator glow and put the hot air in front of it.

    Parameters
    ----------
    lacquer : bpy.types.Material
        The paint of the radiator.
    """
    _glow(lacquer)
    front = devices.RADIATOR_DEPTH[0] - AWAY

    def place(u: float, v: float) -> Point:
        (left, right), z = HOT_AIR.sides, 0.08 + (CEASES - 0.08) * v
        return left + (right - left) * u, front - 0.1 * max(0.0, z - _TOP), z

    flowing("hot air", HOT_AIR, place)


def flowing(name: str, stream: Stream, place: Callable[[float, float], Point]) -> None:
    """Put a sheet of flowing air into the scene. ``turn_on`` makes it visible.

    Parameters
    ----------
    name : str
        The name of the sheet and its material.
    stream : Stream
        How it flows.
    place : Callable[[float, float], Point]
        The shape of the sheet, as ``shapes.grid`` takes it.
    """
    sheet = grid(name, (4, 24), place, _air(name, stream))
    sheet.visible_diffuse = sheet.visible_glossy = False
    sheet.visible_transmission = sheet.visible_shadow = False


def turn_on(name: str, strength: float, seconds: float) -> None:
    """Say how strongly air flows at a moment.

    Parameters
    ----------
    name : str
        The name of the sheet.
    strength : float
        From 0 to 1.
    seconds : float
        The time, which moves it.
    """
    dials = bpy.data.materials[name].node_tree.nodes
    dials["strength"].outputs["Value"].default_value = strength
    dials["seconds"].outputs["Value"].default_value = seconds


def _dial(tree: bpy.types.NodeTree, name: str) -> Socket:
    """Return a number that the film turns, by its name."""
    dial = tree.nodes.new("ShaderNodeValue")
    dial.name = dial.label = name
    dial.outputs["Value"].default_value = 0.0
    return dial.outputs["Value"]


def _glow(lacquer: bpy.types.Material) -> None:
    """Let a paint give off light of its own. It is hottest at the top, where the water comes in."""
    tree = lacquer.node_tree
    nodes, links, sums = tree.nodes, tree.links, Sums(tree)
    seen = nodes.new("ShaderNodeLightPath")
    place = nodes.new("ShaderNodeSeparateXYZ")
    links.new(
        nodes.new("ShaderNodeNewGeometry").outputs["Position"], place.inputs["Vector"]
    )
    high = sums.smooth(place.outputs["Z"], _LOW, _TOP)
    far = sums.smooth(place.outputs["X"], _RIGHT + 0.6, _LEFT)
    hot = sums.math(
        "MULTIPLY", sums.math("ADD", 0.5, sums.math("MULTIPLY", high, 0.7)), far
    )
    to_the_camera = sums.math(
        "MAXIMUM", seen.outputs["Is Camera Ray"], seen.outputs["Is Transmission Ray"]
    )
    glow = sums.math(
        "MULTIPLY", sums.math("MULTIPLY", hot, _dial(tree, "glow")), to_the_camera
    )
    surface = nodes["Principled BSDF"]
    paint = tuple(surface.inputs["Base Color"].default_value)[:3]
    warmer = sums.math("MINIMUM", sums.math("MULTIPLY", glow, 1.9), 0.9)
    links.new(sums.blend(warmer, paint, css(HEATED)), surface.inputs["Base Color"])
    links.new(sums.blend(high, css(WARM), css(HOT)), surface.inputs["Emission Color"])
    links.new(sums.math("MULTIPLY", glow, 0.5), surface.inputs["Emission Strength"])


def _air(name: str, stream: Stream) -> bpy.types.Material:
    """Return air that bends what stands behind it. Its streaks flow and glow."""
    material = bpy.data.materials.new(name)
    tree = material.node_tree
    nodes, links, sums = tree.nodes, tree.links, Sums(tree)
    nodes.remove(nodes["Principled BSDF"])
    seen = nodes.new("ShaderNodeNewGeometry")
    place = nodes.new("ShaderNodeSeparateXYZ")
    links.new(seen.outputs["Position"], place.inputs["Vector"])
    x, z = place.outputs["X"], place.outputs["Z"]
    seconds, strength = _dial(tree, "seconds"), _dial(tree, "strength")
    (left, right), full = stream.sides, stream.full
    length = stream.ceases - full

    def noise(wide: float, high: float, speed: float, detail: float) -> bpy.types.Node:
        node = nodes.new("ShaderNodeTexNoise")
        node.inputs["Scale"].default_value = 1.0
        node.inputs["Detail"].default_value = detail
        rises = sums.math(
            "SUBTRACT",
            sums.math("MULTIPLY", z, high),
            sums.math("MULTIPLY", seconds, speed if length > 0 else -speed),
        )
        at = nodes.new("ShaderNodeCombineXYZ")
        links.new(sums.math("MULTIPLY", x, wide), at.inputs["X"])
        links.new(sums.math("MULTIPLY", seconds, 0.35), at.inputs["Y"])
        links.new(rises, at.inputs["Z"])
        links.new(at.outputs["Vector"], node.inputs["Vector"])
        return node

    sides = sums.math(
        "MULTIPLY",
        sums.smooth(x, left, left + 0.15),
        sums.smooth(x, right, right - 0.15),
    )
    heights = sums.math(
        "MULTIPLY",
        sums.smooth(z, stream.starts, full),
        sums.smooth(z, stream.ceases, full + 0.06 * length),
    )
    there = sums.math("MULTIPLY", sums.math("MULTIPLY", sides, heights), strength)

    waves = sums.vector(
        "SUBTRACT", noise(13, 4.2, 2.6, 1.5).outputs["Color"], (0.5, 0.5, 0.5)
    )
    bent = nodes.new("ShaderNodeVectorMath")
    bent.operation = "SCALE"
    links.new(waves, bent.inputs["Vector"])
    links.new(sums.math("MULTIPLY", there, stream.bends), bent.inputs["Scale"])
    towards = sums.vector(
        "NORMALIZE",
        sums.vector("ADD", seen.outputs["Incoming"], bent.outputs["Vector"]),
        (0, 0, 0),
    )
    clear = nodes.new("ShaderNodeBsdfRefraction")
    clear.inputs["Roughness"].default_value = 0.0
    clear.inputs["IOR"].default_value = 1.33
    links.new(towards, clear.inputs["Normal"])

    streaks = sums.smooth(noise(17, 1.9, 1.5, 2.5).outputs["Fac"], 0.5, 0.78)
    glowing = sums.math("MULTIPLY", streaks, sums.smooth(z, stream.streaks_cease, full))
    light = nodes.new("ShaderNodeEmission")
    links.new(
        sums.blend(
            sums.smooth(z, stream.streaks_cease, full),
            *(css(colour) for colour in stream.colours),
        ),
        light.inputs["Color"],
    )
    links.new(
        sums.math("MULTIPLY", sums.math("MULTIPLY", glowing, there), 0.6),
        light.inputs["Strength"],
    )
    both = nodes.new("ShaderNodeAddShader")
    links.new(clear.outputs["BSDF"], both.inputs[0])
    links.new(light.outputs["Emission"], both.inputs[1])
    links.new(both.outputs["Shader"], nodes["Material Output"].inputs["Surface"])
    return material


def show(strength: float, seconds: float) -> None:
    """Show how strongly the radiator heats.

    Parameters
    ----------
    strength : float
        0 hides everything, 1 is a boost.
    seconds : float
        The time, which lets the air rise.
    """
    bpy.data.objects["hot air"].hide_render = strength <= 0
    turn_on("hot air", strength, seconds)
    lacquer = bpy.data.materials["radiator lacquer"].node_tree.nodes
    lacquer["glow"].outputs["Value"].default_value = 0.75 * strength
