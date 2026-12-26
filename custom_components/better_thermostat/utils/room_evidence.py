"""The one way from the values a thermostat holds into its evidence tracker.

``build_snapshot`` takes it, and so do the benchmark runner and the replay
command. A value that is rounded, converted or left out on the way to the
anomaly detection is then rounded, converted or left out for all of them.
"""

from __future__ import annotations

from typing import TYPE_CHECKING, NamedTuple

from .helpers import convert_to_float
from .stored_values import finite_or_none

if TYPE_CHECKING:
    from collections.abc import Mapping

    from ..core.snapshot import ThermalEvidence
    from .anomaly_evidence import AnomalyEvidenceTracker


class RoomEvidence(NamedTuple):
    """What the evidence tracker reads of a room and its TRVs on one snapshot."""

    thermal: ThermalEvidence
    trv_slopes: dict[str, float | None]
    trv_drops: dict[str, float | None]


def read_room_evidence(
    tracker: AnomalyEvidenceTracker,
    *,
    instance_name: str,
    now_monotonic: float,
    room_temperature: float | None,
    room_temperature_filtered: float | None,
    outdoor_temperature: float | None,
    temperature_slope: float | None,
    heat_loss_rate: float | None,
    cooling_time_constant_minutes: float | None,
    trv_raw_temperatures: Mapping[str, float | None],
    contact_open: bool,
) -> RoomEvidence:
    """Ask the tracker for its evidence on the values a thermostat holds.

    This is the one way from those values into the tracker. Temperatures go
    onto the 0.01 grid the rest of Better Thermostat computes on. The slope
    and the learned rate, both in K/min, and the time constant keep their
    precision.

    Parameters
    ----------
    tracker : AnomalyEvidenceTracker
        The tracker of the room. It is read and not changed.
    instance_name : str
        Name of the thermostat, for the log.
    now_monotonic : float
        Monotonic timestamp of the readings.
    room_temperature : float | None
        Room temperature in degrees Celsius.
    room_temperature_filtered : float | None
        Filtered room temperature in degrees Celsius.
    outdoor_temperature : float | None
        Outdoor temperature in degrees Celsius.
    temperature_slope : float | None
        Slope of the filtered room temperature in ``K/min``.
    heat_loss_rate : float | None
        Learned fall of the idle room in ``K/min``, as a positive number.
    cooling_time_constant_minutes : float | None
        Learned time constant of the idle room in minutes.
    trv_raw_temperatures : Mapping[str, float | None]
        Per-TRV raw temperature readings keyed by ``entity_id``.
    contact_open : bool
        Whether a contact reports the room open.

    Returns
    -------
    RoomEvidence
        The thermal evidence, and per TRV its slope and its drop.
    """
    context = "read_room_evidence()"
    thermal, trv_slopes = tracker.observe_snapshot(
        now_monotonic=now_monotonic,
        room_temperature=convert_to_float(room_temperature, instance_name, context),
        room_temperature_filtered=convert_to_float(
            room_temperature_filtered, instance_name, context
        ),
        outdoor_temperature=convert_to_float(
            outdoor_temperature, instance_name, context
        ),
        temperature_slope_kelvin_per_min=finite_or_none(temperature_slope),
        heat_loss_rate_kelvin_per_min=finite_or_none(heat_loss_rate),
        cooling_time_constant_minutes=finite_or_none(cooling_time_constant_minutes),
        trv_raw_temperatures=trv_raw_temperatures,
        contact_open=contact_open,
    )
    return RoomEvidence(
        thermal=thermal,
        trv_slopes=trv_slopes,
        trv_drops=tracker.trv_temperature_drops(
            now_monotonic=now_monotonic, trv_raw_temperatures=trv_raw_temperatures
        ),
    )
