"""Edge cases a run lays over every room: dead time, radiator size, valve curve.

The rooms of the matrix are fitted to measured data and run motorised
valves on a heat source that is always ready. Real installations stray
from that in ways the controller cannot see, and each edge case here
takes one of them to a level a datasheet or a field study supports:

* **Dead time.** A thermoelectric actuator on an underfloor manifold
  waits about 1 to 2 min before it moves and needs 3 to 4.5 min for its
  stroke (Danfoss TWA-A, IMI Heimeier EMOtec, Sauter AXS 215S). A boiler's
  anti-cycling lock holds the burner off for up to 13 min at a 40 °C flow
  target (Vaillant ecoTEC, default 20 min setting), and a heat pump starts
  its compressor at most three times an hour (Dimplex). The plant sees
  every valve command that much later.
* **Radiator size.** Radiators in existing houses give 0.5 to 4.5 times
  the room's design heat load (Østergaard & Svendsen 2018, 11 584 Danish
  rooms) and 1 to 6 times within one house (OPTIMUS); more than a quarter
  of Danish houses built before 1973 are undersized. The scale multiplies
  the fitted radiator's output.
* **Valve curve.** A thermostatic valve insert passes most of its flow in
  the first fifth of its lift (Oventrop type A, Danfoss RA-N), where the
  fitted rooms run equal-percentage and linear valves. The quick-opening
  valve replaces the room's (``actuator.ActuatorProfile.QUICK_OPENING``).

An edge case changes the plant and valve the reference runs on as well,
so every score stays relative to what the room allows.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
import math

from .actuator import ActuatorParams, ActuatorProfile
from .plant import PlantParams
from .scenarios import ScenarioConfig


@dataclass(frozen=True)
class EdgeCase:
    """An edge case laid over every plant and valve of a run.

    ``dead_time_s`` delays every valve command on its way to the radiator.
    ``radiator_scale`` multiplies the radiator-to-room coupling, so the
    radiator gives off that multiple of the room's own at the same water
    and room temperatures: below 1 undersized, above 1 oversized.
    ``quick_opening_valve`` replaces every valve with a quick-opening one.
    The default changes nothing.
    """

    dead_time_s: float = 0.0
    radiator_scale: float = 1.0
    quick_opening_valve: bool = False

    def __post_init__(self) -> None:
        """Reject a negative dead time or a radiator that gives off nothing.

        Raises
        ------
        ValueError
            If a field is not finite, the dead time is negative or the
            radiator scale is not positive.
        """
        if not (math.isfinite(self.dead_time_s) and self.dead_time_s >= 0.0):
            raise ValueError(
                f"EdgeCase dead_time_s must be finite and >= 0, got {self.dead_time_s}"
            )
        if not (math.isfinite(self.radiator_scale) and self.radiator_scale > 0.0):
            raise ValueError(
                "EdgeCase radiator_scale must be finite and > 0, got "
                f"{self.radiator_scale}"
            )

    @property
    def is_neutral(self) -> bool:
        """Return whether the edge case leaves every plant and valve as it is."""
        return self == EdgeCase()

    def plant(self, plant: PlantParams) -> PlantParams:
        """Return ``plant`` under this edge case.

        The dead time adds to any transport delay the plant already has.
        """
        if self.dead_time_s == 0.0 and self.radiator_scale == 1.0:
            return plant
        return replace(
            plant,
            valve_command_delay_s=plant.valve_command_delay_s + self.dead_time_s,
            coupling_rad_room=plant.coupling_rad_room * self.radiator_scale,
        )

    def scenario(self, scenario: ScenarioConfig) -> ScenarioConfig:
        """Return ``scenario`` with this edge case's valve, if it has one.

        The quick-opening valve keeps the deadband, hysteresis and
        quantisation of the scenario's valve.
        """
        if not self.quick_opening_valve:
            return scenario
        valve = scenario.actuator_params or ActuatorParams()
        return replace(
            scenario,
            actuator_params=replace(valve, profile=ActuatorProfile.QUICK_OPENING),
        )

    def describe(self) -> str:
        """Return how a report names this edge case."""
        parts = []
        if self.dead_time_s:
            parts.append(f"valve dead time {self.dead_time_s:g} s")
        if self.radiator_scale != 1.0:
            parts.append(f"radiator output x{self.radiator_scale:g}")
        if self.quick_opening_valve:
            parts.append("quick-opening valve")
        return ", ".join(parts) or "none"
