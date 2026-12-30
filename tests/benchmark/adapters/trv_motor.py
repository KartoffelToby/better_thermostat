"""The motor of a TRV that runs its own regulation loop.

A TRV that regulates itself (the offset modes, and the indirect TRVs behind
a setpoint) computes the opening it wants from its own P-loop, which moves
with every change of its reading. Its firmware does not start the motor for
each of them: it holds the valve where it is until the opening it wants lies
a deadband away, and only a close or a full opening is driven at once, to
the stroke's end. DESIGN.md §8 (actuator) gives the value.
"""

from __future__ import annotations

from typing import Any

#: How far the opening a self-regulating TRV wants must lie from where its
#: valve stands before the motor starts, in percent of the stroke. One value
#: for every TRV family; DESIGN.md §8 (actuator) gives the reasoning.
MOTOR_DEADBAND_PERCENT = 5.0


class TrvMotor:
    """Hold a TRV's valve until the opening it wants moves a deadband away.

    ``deadband_percent`` of 0 follows every opening.

    Raises
    ------
    ValueError
        If ``deadband_percent`` is negative or not finite.
    """

    def __init__(self, deadband_percent: float = MOTOR_DEADBAND_PERCENT) -> None:
        if not 0.0 <= deadband_percent < float("inf"):
            raise ValueError(
                f"motor deadband must be finite and >= 0, got {deadband_percent}"
            )
        self.deadband_percent = deadband_percent
        self._position: float | None = None

    @property
    def position(self) -> float | None:
        """Return the opening the valve holds, or ``None`` before the first drive."""
        return self._position

    def drive(self, wanted_percent: float, standing_percent: float = 0.0) -> float:
        """Return where the valve stands after the TRV wants ``wanted_percent``.

        ``standing_percent`` is where the valve stands when the motor has
        not moved yet, as after a restart: the valve keeps its position.
        A close or a full opening is driven at once; any other opening
        only from a deadband away.
        """
        if self._position is None:
            self._position = standing_percent
        at_end = wanted_percent in (0.0, 100.0)
        moved = abs(wanted_percent - self._position)
        if (at_end and moved > 0.0) or moved >= self.deadband_percent:
            self._position = wanted_percent
        return self._position

    def export_state(self) -> dict[str, Any]:
        """Return where the valve stands, for a restart."""
        return {"motor_position": self._position}

    def restore(self, prior: dict[str, Any] | None) -> None:
        """Take where the valve stands from :meth:`export_state`'s snapshot."""
        stored = prior.get("motor_position") if prior is not None else None
        self._position = float(stored) if isinstance(stored, (int, float)) else None
