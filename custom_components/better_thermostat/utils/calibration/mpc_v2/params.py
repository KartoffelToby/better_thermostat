"""MPC v2 tuning surface and plant priors."""

from __future__ import annotations

from collections.abc import Mapping
from dataclasses import dataclass, field, replace
from types import MappingProxyType
from typing import Final

from ..mpc_v2_internals.dob import DobParams
from ..mpc_v2_internals.governor import GovernorParams
from ..mpc_v2_internals.kalman import KalmanParams
from ..mpc_v2_internals.plant import PlantParams
from ..mpc_v2_internals.qp_optimiser import QpParams
from ..plant_preset import MpcV2PlantPreset
from ..send_on_delta import MIN_WRITE_DELTA_PERCENT


@dataclass
class MpcV2Params:
    """Tuning surface for MPC v2.

    Defaults target a representative residential envelope; per-room overrides
    flow through the BT options flow.
    """

    plant: PlantParams = field(default_factory=PlantParams)
    kalman: KalmanParams = field(default_factory=KalmanParams)
    dob: DobParams = field(default_factory=DobParams)
    qp: QpParams = field(default_factory=QpParams)
    governor: GovernorParams = field(default_factory=GovernorParams)
    # Observer / plant-simulation cadence (Kalman, Smith). QP cadence lives
    # on ``qp.step_s``.
    plant_step_s: float = 30.0
    # Send-on-delta: a new opening is sent only when it differs from the one
    # last sent by at least this many percentage points.
    min_write_delta_percent: float = MIN_WRITE_DELTA_PERCENT
    # How long, in seconds, smaller changes in one direction stay unsent.
    # Sensor noise turns the change around well within it. One that lasts is
    # an opening that does not hold the room: kept any longer, it lets the
    # room drift until the valve jumps past the right opening, over and over.
    small_change_hold_s: float = 3600.0


# The valve dead time every preset assumes. Thermoelectric actuators, boiler
# anti-cycling and heat-pump start limits delay a valve command by minutes;
# an assumed 300 s recovers part of that when it is there and costs nothing
# on a valve that acts at once, where a longer assumption does.
ASSUMED_VALVE_DEAD_TIME_S: Final = 300.0


# Static plant priors per room size. The presets differ only in
# ``tau_room_min`` — the envelope speed that tracks room size. Gain, radiator
# time constant and coupling stay at the robust default: across realistic
# plant profiles ``gain_heater`` does not correlate with room size, so a
# single ~2.0 prior is more robust than size-scaled values.
PLANT_PRESETS: Final[Mapping[MpcV2PlantPreset, PlantParams]] = MappingProxyType(
    {
        MpcV2PlantPreset.SMALL_ROOM: PlantParams(
            tau_room_min=180.0,
            tau_rad_min=15.0,
            gain_heater=2.0,
            coupling_rad_room=1.0,
            valve_command_delay_s=ASSUMED_VALVE_DEAD_TIME_S,
        ),
        MpcV2PlantPreset.MEDIUM_ROOM: PlantParams(
            tau_room_min=480.0,
            tau_rad_min=15.0,
            gain_heater=2.0,
            coupling_rad_room=1.0,
            valve_command_delay_s=ASSUMED_VALVE_DEAD_TIME_S,
        ),
        MpcV2PlantPreset.LARGE_ROOM: PlantParams(
            tau_room_min=720.0,
            tau_rad_min=15.0,
            gain_heater=2.0,
            coupling_rad_room=1.0,
            valve_command_delay_s=ASSUMED_VALVE_DEAD_TIME_S,
        ),
    }
)


# The room size AUTO runs. MPC v2 plans one hour ahead and regulates best on
# a room model of about 480 min, including rooms whose own response is far
# slower; a model fitted to such a room makes it swing. AUTO therefore runs a
# fixed room model and adapts through the disturbance observer alone.
AUTO_ROOM_SIZE: Final = MpcV2PlantPreset.MEDIUM_ROOM


def make_plant_prior(preset: MpcV2PlantPreset | None = None) -> PlantParams:
    """Return the static RC2 plant prior for ``preset``, an independent copy.

    ``MpcV2PlantPreset.AUTO`` and ``None`` yield the prior of
    :data:`AUTO_ROOM_SIZE`.
    """
    if preset is None or preset == MpcV2PlantPreset.AUTO:
        preset = AUTO_ROOM_SIZE
    return replace(PLANT_PRESETS[preset])
