"""Read the state of each TRV's writes from what the thermostat holds."""

from __future__ import annotations

from typing import TYPE_CHECKING

from ..core.trv_status import TrvConditions, TrvStatus, room_trv_status, trv_status
from .helpers import device_released
from .watcher import is_trv_available

if TYPE_CHECKING:
    from ..climate import BetterThermostat
    from ..trv import Trv


def trv_conditions(self: BetterThermostat, entity_id: str, trv: Trv) -> TrvConditions:
    """Return what the thermostat knows about the writes to one TRV."""
    return TrvConditions(
        released=device_released(self, entity_id),
        unavailable=not is_trv_available(self, entity_id),
        initializing=trv.awaiting_initialization,
        failing_writes=tuple(sorted(trv.unreachable_write_channels)),
        setpoint_not_applied=trv.setpoint_unapplied_reported,
        refused_valve_writes=trv.refused_valve_writes,
        offset_at_limit=trv.calibration_offset_at_limit_reported,
    )


def trv_status_details(
    self: BetterThermostat, entity_id: str, trv: Trv
) -> dict[str, object]:
    """Return the state of one TRV and what it rests on, as published.

    Only what names a problem is listed next to the state, so a TRV that
    is fine publishes its state alone.
    """
    conditions = trv_conditions(self, entity_id, trv)
    details: dict[str, object] = {"status": trv_status(conditions).value}
    if conditions.failing_writes:
        details["failing_writes"] = list(conditions.failing_writes)
        details["failing_since"] = min(
            outage.since for outage in trv.unreachable_write_channels.values()
        ).isoformat()
    if conditions.refused_valve_writes:
        details["refused_valve_writes"] = conditions.refused_valve_writes
    return details


def room_trv_statuses(
    self: BetterThermostat,
) -> tuple[TrvStatus, dict[str, dict[str, object]]]:
    """Return the most severe state of the room's TRVs, and each TRV's."""
    details = {
        entity_id: trv_status_details(self, entity_id, trv)
        for entity_id, trv in self.real_trvs.items()
    }
    room = room_trv_status(TrvStatus(entry["status"]) for entry in details.values())
    return room, details
