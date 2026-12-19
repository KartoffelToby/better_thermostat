"""Smith predictor — roll the observer state forward through in-flight commands.

When ``valve_command_delay_s`` > 0 (a thermoelectric actuator, a cold pipe or
an idle heat source), the radiator receives each command that much later.
The Kalman state reflects the plant *as it is now*, but a new command acts
only after the commands already in flight. The Smith predictor runs those
through the plant model, each for exactly as long as it will act, so the
optimiser plans from the state the new command meets.
"""

from __future__ import annotations

from ._types import FloatArray
from .plant import PlantModelRC2


class SmithPredictor:
    """Rolls the observer state forward through in-flight valve commands."""

    def __init__(self, plant: PlantModelRC2) -> None:
        """Bind the plant model used to replay in-flight commands.

        Parameters
        ----------
        plant : PlantModelRC2
            RC2 plant whose one-step propagator rolls the observer state
            forward through the queued valve commands.
        """
        self.plant = plant

    def predict(
        self,
        x_now: FloatArray,
        commands_in_flight: list[tuple[float, float]],
        T_outdoor: float,
        disturbance_rate: float = 0.0,
    ) -> FloatArray:
        """Propagate ``x_now`` through the commands still on their way to the radiator.

        ``commands_in_flight`` holds ``(duration_s, u)`` pairs, oldest first,
        that together span the dead time: the commands sent over the last
        ``dead_time_s``, which the radiator receives over the next. Returns
        the state the plan starts from once they have arrived; with none in
        flight, a copy of ``x_now``.
        """
        x = x_now.copy()
        for duration_s, u in commands_in_flight:
            x = self.plant.propagate(x, u, T_outdoor, duration_s, disturbance_rate)
        return x
