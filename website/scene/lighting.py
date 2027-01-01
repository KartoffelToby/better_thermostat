"""How strong every lamp is in a state of the room."""

import bpy
from shots import State


def light_up(state: State) -> None:
    """Give all lamps in the room and around the model their strength.

    Parameters
    ----------
    state : State
        What the room is like.
    """
    for name, power in (
        ("lamp", 24 * state.lamp),
        ("lamp glow", 22 * state.lamp),
        ("sky", 90 * state.sky),
        ("fill", 12 * state.fill),
        ("heat up", 4 * state.heat),
        ("heat out", 3 * state.heat),
        ("studio key", 500 * state.studio),
        ("studio rim", 420 * state.studio),
        ("studio garden", 170 * state.studio + 60 * state.garden),
        ("moon", 420 * state.moon),
        ("sun", 4.0 * state.sun),
        ("rainbow", 7000 * state.rainbow),
    ):
        bpy.data.objects[name].data.energy = power
