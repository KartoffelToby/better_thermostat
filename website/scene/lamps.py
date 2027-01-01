"""Lamps like those of a photographer: large, soft, and brighter in the middle.

Metal, lacquer and glass mirror every lamp. One with a hard edge makes them
look computed, so each of these fades out towards its edges.
"""

import math

import bpy
from mathutils import Vector
from shapes import Point

WARM = 3100.0
COLD = 9500.0
FADED_AT_BOTH_ENDS = 0.3
LIGHT_THAT_IS_LEFT = 0.35


def softbox(
    name: str,
    at: Point,
    aim: Point,
    size: tuple[float, float],
    power: float,
    kelvin: float,
    mirrored: bool = True,
) -> bpy.types.Object:
    """Return a large lamp that the camera does not see.

    Parameters
    ----------
    name : str
        The name of the new lamp.
    at : Point
        Where it stands.
    aim : Point
        What it lights.
    size : tuple[float, float]
        Its width and height.
    power : float
        How strong it is, in watts of light.
    kelvin : float
        The colour of its light.
    mirrored : bool
        Whether shining things show it.
    """
    lamp = bpy.data.lights.new(name, "AREA")
    lamp.shape = "RECTANGLE"
    lamp.size, lamp.size_y = size
    lamp.energy = power
    lamp.use_temperature, lamp.temperature = True, kelvin
    box = bpy.data.objects.new(name, lamp)
    box.location = at
    box.rotation_euler = (Vector(aim) - Vector(at)).to_track_quat("-Z", "Y").to_euler()
    box.visible_camera = box.visible_transmission = False
    box.visible_glossy = mirrored
    bpy.context.scene.collection.objects.link(box)
    _fade(lamp)
    return box


def _fade(lamp: bpy.types.AreaLight) -> None:
    lamp.use_nodes = True
    tree = lamp.node_tree
    nodes, links = tree.nodes, tree.links
    place = nodes.new("ShaderNodeSeparateXYZ")
    links.new(
        nodes.new("ShaderNodeNewGeometry").outputs["Parametric"], place.inputs["Vector"]
    )
    strength = None
    for axis in ("X", "Y"):
        for dark, bright in (
            (0.0, FADED_AT_BOTH_ENDS),
            (1.0, 1.0 - FADED_AT_BOTH_ENDS),
        ):
            ramp = nodes.new("ShaderNodeMapRange")
            ramp.interpolation_type = "SMOOTHERSTEP"
            (
                ramp.inputs["From Min"].default_value,
                ramp.inputs["From Max"].default_value,
            ) = dark, bright
            links.new(place.outputs[axis], ramp.inputs["Value"])
            if strength is None:
                ramp.inputs["To Max"].default_value = 1 / LIGHT_THAT_IS_LEFT
                strength = ramp.outputs["Result"]
                continue
            both = nodes.new("ShaderNodeMath")
            both.operation = "MULTIPLY"
            links.new(strength, both.inputs[0])
            links.new(ramp.outputs["Result"], both.inputs[1])
            strength = both.outputs["Value"]
    links.new(strength, nodes["Emission"].inputs["Strength"])


def bulb(
    name: str, at: Point, power: float, kelvin: float, radius: float
) -> bpy.types.Object:
    """Return a glowing ball that the camera does not see.

    Parameters
    ----------
    name : str
        The name of the new lamp.
    at : Point
        Its middle.
    power : float
        How strong it is, in watts of light.
    kelvin : float
        The colour of its light.
    radius : float
        Its size. A larger one throws softer shadows.
    """
    lamp = bpy.data.lights.new(name, "POINT")
    lamp.energy, lamp.shadow_soft_size = power, radius
    lamp.use_temperature, lamp.temperature = True, kelvin
    ball = bpy.data.objects.new(name, lamp)
    ball.location = at
    ball.visible_camera = ball.visible_transmission = False
    bpy.context.scene.collection.objects.link(ball)
    return ball


def leave_dark(lamp: bpy.types.Object, *things: bpy.types.Object) -> None:
    """Let a lamp light everything but some things.

    Parameters
    ----------
    lamp : bpy.types.Object
        The lamp.
    *things : bpy.types.Object
        What it does not reach.
    """
    spared = bpy.data.collections.new(f"{lamp.name} leaves dark")
    for thing in things:
        spared.objects.link(thing)
    for entry in spared.collection_objects:
        entry.light_linking.link_state = "EXCLUDE"
    lamp.light_linking.receiver_collection = spared


def winter_sky(
    file: str, strength: float, turn: float, tint: tuple[float, float, float]
) -> bpy.types.World:
    """Put a photographed landscape around the house.

    Parameters
    ----------
    file : str
        The panorama.
    strength : float
        How bright it is.
    turn : float
        By how many degrees it is turned.
    tint : tuple[float, float, float]
        The colour of the hour, as a factor for red, green and blue.
    """
    world = bpy.data.worlds.new("winter")
    nodes, links = world.node_tree.nodes, world.node_tree.links
    around = nodes.new("ShaderNodeTexEnvironment")
    around.image = bpy.data.images.load(file, check_existing=True)
    turned = nodes.new("ShaderNodeMapping")
    turned.inputs["Rotation"].default_value = (0, 0, math.radians(turn))
    links.new(
        nodes.new("ShaderNodeTexCoord").outputs["Generated"], turned.inputs["Vector"]
    )
    links.new(turned.outputs["Vector"], around.inputs["Vector"])
    hour = nodes.new("ShaderNodeMix")
    hour.data_type, hour.blend_type = "RGBA", "MULTIPLY"
    hour.inputs["Factor"].default_value = 1.0
    links.new(around.outputs["Color"], hour.inputs["A"])
    hour.inputs["B"].default_value = (*tint, 1)
    links.new(hour.outputs["Result"], nodes["Background"].inputs["Color"])
    nodes["Background"].inputs["Strength"].default_value = strength
    bpy.context.scene.world = world
    return world
