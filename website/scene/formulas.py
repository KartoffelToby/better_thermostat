"""Formulas as shader nodes, for the materials that calculate what they show."""

import bpy
from shapes import Point

Socket = bpy.types.NodeSocket
Box = tuple[Point, Point]


class Sums:
    """Writes formulas as shader nodes."""

    def __init__(self, tree: bpy.types.NodeTree) -> None:
        self.tree = tree

    def math(
        self, operation: str, one: Socket | float, other: Socket | float = 0.0
    ) -> Socket:
        """Return what comes out of two numbers."""
        node = self.tree.nodes.new("ShaderNodeMath")
        node.operation = operation
        for index, value in enumerate((one, other)):
            self._give(node.inputs[index], value)
        return node.outputs["Value"]

    def vector(
        self, operation: str, one: Socket | Point, other: Socket | Point
    ) -> Socket:
        """Return what comes out of two vectors."""
        node = self.tree.nodes.new("ShaderNodeVectorMath")
        node.operation = operation
        for index, value in enumerate((one, other)):
            self._give(node.inputs[index], value)
        return node.outputs[
            "Value" if operation in {"LENGTH", "DOT_PRODUCT"} else "Vector"
        ]

    def _give(self, socket: Socket, value: Socket | Point | float) -> None:
        if isinstance(value, Socket):
            self.tree.links.new(value, socket)
        else:
            socket.default_value = value

    def near(self, place: Socket, box: Box, reach: float) -> Socket:
        """Return 1 inside a box, and less the farther a place is away from it."""
        low, high = box
        middle = tuple((a + b) / 2 for a, b in zip(low, high, strict=True))
        half = tuple((b - a) / 2 for a, b in zip(low, high, strict=True))
        aside = self.vector(
            "ABSOLUTE", self.vector("SUBTRACT", place, middle), (0, 0, 0)
        )
        beyond = self.vector("MAXIMUM", self.vector("SUBTRACT", aside, half), (0, 0, 0))
        away = self.vector("LENGTH", beyond, (0, 0, 0))
        return self.math("EXPONENT", self.math("DIVIDE", away, -reach))

    def smooth(self, value: Socket, start: float, end: float) -> Socket:
        """Return 0 at the start, 1 at the end and a soft way between them. The end can be the smaller one."""
        node = self.tree.nodes.new("ShaderNodeMapRange")
        node.interpolation_type = "SMOOTHSTEP"
        self._give(node.inputs["Value"], value)
        low, high = sorted((start, end))
        node.inputs["From Min"].default_value = low
        node.inputs["From Max"].default_value = high
        if start > end:
            node.inputs["To Min"].default_value = 1.0
            node.inputs["To Max"].default_value = 0.0
        return node.outputs["Result"]

    def blend(
        self,
        share: Socket,
        one: tuple[float, float, float],
        other: tuple[float, float, float],
    ) -> Socket:
        """Return a colour between two others."""
        node = self.tree.nodes.new("ShaderNodeMix")
        node.data_type = "RGBA"
        self._give(node.inputs["Factor"], share)
        node.inputs["A"].default_value = (*one, 1)
        node.inputs["B"].default_value = (*other, 1)
        return node.outputs["Result"]
