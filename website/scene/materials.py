"""What the things in the room are made of."""

from pathlib import Path

import bpy

Colour = tuple[float, float, float]

scans = Path()
"""The folder that ``fetch.ts`` filled. ``film.py`` sets it before it builds the room."""


def css(colour: str) -> Colour:
    """Return a ``#rrggbb`` colour as linear RGB.

    Parameters
    ----------
    colour : str
        The colour as it is written in CSS.
    """
    channels = [int(colour[index : index + 2], 16) / 255 for index in (1, 3, 5)]
    red, green, blue = (
        value / 12.92 if value <= 0.04045 else ((value + 0.055) / 1.055) ** 2.4
        for value in channels
    )
    return red, green, blue


def _new(
    name: str,
) -> tuple[bpy.types.Material, bpy.types.ShaderNodeTree, bpy.types.ShaderNode]:
    material = bpy.data.materials.new(name)
    tree = material.node_tree
    return material, tree, tree.nodes["Principled BSDF"]


def plain(
    name: str,
    colour: str,
    rough: float,
    metal: float = 0.0,
    coat: float = 0.0,
    grain: float = 0.0,
    grain_size: float = 900.0,
    soft: float = 0.0,
) -> bpy.types.Material:
    """Return plastic, lacquer or metal with the fine unevenness of a real surface.

    Parameters
    ----------
    name : str
        The name of the new material.
    colour : str
        Its colour as it is written in CSS.
    rough : float
        How dull it is, from 0 to 1.
    metal : float
        1 for metal.
    coat : float
        How much clear lacquer lies on it.
    grain : float
        How deep its fine structure is, in metres.
    grain_size : float
        How fine that structure is.
    soft : float
        How far light goes into it, in metres.
    """
    material, tree, surface = _new(name)
    surface.inputs["Base Color"].default_value = (*css(colour), 1)
    surface.inputs["Metallic"].default_value = metal
    surface.inputs["Coat Weight"].default_value = coat
    surface.inputs["Coat Roughness"].default_value = 0.08
    if soft:
        surface.inputs["Subsurface Weight"].default_value = 1.0
        surface.inputs["Subsurface Radius"].default_value = (1.0, 0.9, 0.8)
        surface.inputs["Subsurface Scale"].default_value = soft
    uneven = tree.nodes.new("ShaderNodeTexNoise")
    uneven.inputs["Scale"].default_value = 28
    uneven.inputs["Detail"].default_value = 6
    place = tree.nodes.new("ShaderNodeTexCoord")
    tree.links.new(place.outputs["Object"], uneven.inputs["Vector"])
    dull = tree.nodes.new("ShaderNodeMapRange")
    dull.inputs["To Min"].default_value = rough * 0.82
    dull.inputs["To Max"].default_value = min(1.0, rough * 1.18)
    tree.links.new(uneven.outputs["Fac"], dull.inputs["Value"])
    tree.links.new(dull.outputs["Result"], surface.inputs["Roughness"])
    if grain:
        fine = tree.nodes.new("ShaderNodeTexNoise")
        fine.inputs["Scale"].default_value = grain_size
        fine.inputs["Detail"].default_value = 3
        tree.links.new(place.outputs["Object"], fine.inputs["Vector"])
        bump = tree.nodes.new("ShaderNodeBump")
        bump.inputs["Strength"].default_value = 1.0
        bump.inputs["Distance"].default_value = grain
        tree.links.new(fine.outputs["Fac"], bump.inputs["Height"])
        tree.links.new(bump.outputs["Normal"], surface.inputs["Normal"])
    return material


def scanned(
    name: str,
    tint: str | None = None,
    bright: float = 1.0,
    rough: tuple[float, float] = (0.0, 1.0),
    relief: float = 1.0,
    coat: float = 0.0,
    see_through: float = 0.0,
    sheen: float = 0.0,
    coat_rough: float = 0.22,
) -> bpy.types.Material:
    """Return a photographed surface.

    Parameters
    ----------
    name : str
        The name of the scan in ``scans.json``.
    tint : str | None
        Replaces the hue of the photograph and keeps its light and dark.
    bright : float
        Makes the colour lighter or darker.
    rough : tuple[float, float]
        The dullness that black and white of the scan stand for.
    relief : float
        How deep the structure looks. 1 is the depth of the scan.
    coat : float
        How much clear lacquer lies on it.
    see_through : float
        How much light comes through from behind, for thin cloth.
    sheen : float
        How much the fibres of a cloth shine at a flat angle.
    coat_rough : float
        How dull the lacquer is. A small number mirrors the room.
    """
    material, tree, surface = _new(name)
    nodes, links = tree.nodes, tree.links

    def image(kind: str, data: bool) -> bpy.types.ShaderNode:
        node = nodes.new("ShaderNodeTexImage")
        node.image = bpy.data.images.load(
            str(scans / name / f"{kind}.jpg"), check_existing=True
        )
        node.image.colorspace_settings.name = "Non-Color" if data else "sRGB"
        return node

    colour = image("colour", data=False).outputs["Color"]
    if tint:
        grey = nodes.new("ShaderNodeRGBToBW")
        links.new(colour, grey.inputs["Color"])
        mix = nodes.new("ShaderNodeMix")
        mix.data_type, mix.blend_type = "RGBA", "MULTIPLY"
        mix.inputs["Factor"].default_value = 1.0
        links.new(grey.outputs["Val"], mix.inputs["A"])
        mix.inputs["B"].default_value = (
            *(bright * channel for channel in css(tint)),
            1,
        )
        colour = mix.outputs["Result"]
    elif bright != 1.0:
        lighter = nodes.new("ShaderNodeHueSaturation")
        lighter.inputs["Value"].default_value = bright
        links.new(colour, lighter.inputs["Color"])
        colour = lighter.outputs["Color"]
    links.new(colour, surface.inputs["Base Color"])
    dull = nodes.new("ShaderNodeMapRange")
    dull.inputs["To Min"].default_value, dull.inputs["To Max"].default_value = rough
    links.new(image("rough", data=True).outputs["Color"], dull.inputs["Value"])
    links.new(dull.outputs["Result"], surface.inputs["Roughness"])
    normal = nodes.new("ShaderNodeNormalMap")
    normal.inputs["Strength"].default_value = relief
    links.new(image("normal", data=True).outputs["Color"], normal.inputs["Color"])
    links.new(normal.outputs["Normal"], surface.inputs["Normal"])
    surface.inputs["Coat Weight"].default_value = coat
    surface.inputs["Coat Roughness"].default_value = coat_rough
    surface.inputs["Sheen Weight"].default_value = sheen
    if see_through:
        behind = nodes.new("ShaderNodeBsdfTranslucent")
        links.new(colour, behind.inputs["Color"])
        links.new(normal.outputs["Normal"], behind.inputs["Normal"])
        both = nodes.new("ShaderNodeMixShader")
        both.inputs["Fac"].default_value = see_through
        links.new(surface.outputs["BSDF"], both.inputs[1])
        links.new(behind.outputs["BSDF"], both.inputs[2])
        links.new(both.outputs["Shader"], nodes["Material Output"].inputs["Surface"])
    return material


def shining(name: str, colour: str, strength: float) -> bpy.types.Material:
    """Return something that gives off light. Its strength is the value ``strength`` of the material.

    Parameters
    ----------
    name : str
        The name of the new material.
    colour : str
        The colour of the light as it is written in CSS.
    strength : float
        How bright it is.
    """
    material, tree, surface = _new(name)
    light = tree.nodes.new("ShaderNodeEmission")
    light.inputs["Color"].default_value = (*css(colour), 1)
    light.inputs["Strength"].default_value = strength
    tree.links.new(
        light.outputs["Emission"], tree.nodes["Material Output"].inputs["Surface"]
    )
    tree.nodes.remove(surface)
    return material


def brightness_of(material: bpy.types.Material) -> bpy.types.NodeSocket:
    """Return the socket that says how bright a shining material is.

    Parameters
    ----------
    material : bpy.types.Material
        A material that ``shining`` made.
    """
    return material.node_tree.nodes["Emission"].inputs["Strength"]


def picture(name: str, file: Path, strength: float) -> bpy.types.Material:
    """Return a screen that shows a picture behind glass.

    Parameters
    ----------
    name : str
        The name of the new material.
    file : Path
        The picture.
    strength : float
        How bright the screen is.
    """
    material, tree, surface = _new(name)
    image = tree.nodes.new("ShaderNodeTexImage")
    image.image = bpy.data.images.load(str(file), check_existing=True)
    surface.inputs["Base Color"].default_value = (0.004, 0.004, 0.005, 1)
    surface.inputs["Roughness"].default_value = 0.09
    tree.links.new(image.outputs["Color"], surface.inputs["Emission Color"])
    surface.inputs["Emission Strength"].default_value = strength
    return material


def glass(
    name: str, colour: str = "#ffffff", rough: float = 0.0, casts_no_shadow: bool = True
) -> bpy.types.Material:
    """Return clear glass.

    Parameters
    ----------
    name : str
        The name of the new material.
    colour : str
        Its tint.
    rough : float
        How frosted it is.
    casts_no_shadow : bool
        Lets the light of lamps through directly, as a thin pane does.
    """
    material, tree, surface = _new(name)
    surface.inputs["Base Color"].default_value = (*css(colour), 1)
    surface.inputs["Transmission Weight"].default_value = 1.0
    surface.inputs["Roughness"].default_value = rough
    surface.inputs["IOR"].default_value = 1.45
    if casts_no_shadow:
        nodes, links = tree.nodes, tree.links
        path, clear, both = (
            nodes.new("ShaderNodeLightPath"),
            nodes.new("ShaderNodeBsdfTransparent"),
            nodes.new("ShaderNodeMixShader"),
        )
        links.new(path.outputs["Is Shadow Ray"], both.inputs["Fac"])
        links.new(surface.outputs["BSDF"], both.inputs[1])
        links.new(clear.outputs["BSDF"], both.inputs[2])
        links.new(both.outputs["Shader"], nodes["Material Output"].inputs["Surface"])
    return material


def frosted(name: str, rough: float) -> bpy.types.Material:
    """Return clear plastic with a dull surface, through which things are seen blurred.

    Parameters
    ----------
    name : str
        The name of the new material.
    rough : float
        How dull it is.
    """
    material = glass(name, "#f4faf8", rough)
    surface = material.node_tree.nodes["Principled BSDF"]
    surface.inputs["Transmission Weight"].default_value = 0.9
    return material


def splitting_glass(name: str, index: float, abbe: float) -> bpy.types.Material:
    """Return clear glass that splits white light into its colours.

    Parameters
    ----------
    name : str
        The name of the new material.
    index : float
        How strongly it bends light, 1.5 for a window and 1.6 for crystal.
    abbe : float
        A small number splits the colours further. Real crystal has about 35.
    """
    material, _, surface = _new(name)
    surface.inputs["Base Color"].default_value = (1, 1, 1, 1)
    surface.inputs["Transmission Weight"].default_value = 1.0
    surface.inputs["Roughness"].default_value = 0.0
    surface.inputs["IOR"].default_value = index
    surface.inputs["Transmission Dispersion Scale"].default_value = 1.0
    surface.inputs["Transmission Dispersion Abbe Number"].default_value = abbe
    return material
