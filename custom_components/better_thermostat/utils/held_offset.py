"""The calibration offset a TRV reports, where it is not the one last written.

The startup writes the offset back to zero and reads it before a device that
reports over MQTT has echoed that write, so it records the offset from before.
A TRV can also drop or change its offset on its own. Either way its reading
contains the offset it reports and not the one on record.
"""

from __future__ import annotations

from datetime import timedelta
import math
from typing import TYPE_CHECKING, Final

from homeassistant.util import dt as dt_util

from custom_components.better_thermostat.adapters.base import published_reading
from custom_components.better_thermostat.model_fixes.model_quirks import (
    offset_from_device,
)
from custom_components.better_thermostat.utils.const import CalibrationOutput
from custom_components.better_thermostat.utils.helpers import (
    convert_to_float,
    state_is_live,
)

if TYPE_CHECKING:
    from homeassistant.core import State

    from custom_components.better_thermostat.climate import BetterThermostat
    from custom_components.better_thermostat.trv import Trv

# Floor for the commanded-vs-reported offset comparison. One declared offset
# step is the right window only while that step describes the grid the device
# reports on; an adapter declaring a nominal 0.01 K step describes a
# continuous range instead, and any report rounded coarser than that then reads
# as a divergence the write gate re-asserts on every control cycle. The floor
# covers those roundings and stays below the 0.1 K resolution a TRV reports its
# own temperature at, so no calibration error the room can feel hides beneath
# it. The setpoint channel's read-back tolerance describes a different
# comparison, so the offset channel carries its own floor.
OFFSET_MATCH_TOLERANCE_K: Final = 0.05

# How long a TRV may take to report a reading that contains the offset it
# reports. Without a new reading by then, the one held is used.
READING_FOLLOWS_OFFSET_TIMEOUT_SECONDS: Final = 360.0

# A device that reports reading and offset in one message updates both entities
# within moments, in either order, so a reading this much older than the offset
# still belongs to it.
SAME_REPORT_SECONDS: Final = 0.5


def offset_match_tolerance(self: BetterThermostat, entity_id: str) -> float:
    """Per-device tolerance for the commanded-vs-reported offset comparison.

    A written offset travels to the device as a count of its declared
    step, and the ZHA number platform truncates that count toward zero
    (``int(value / step)``). Float division lands just short of the
    whole number, so a value written as 6.3 arrives as
    ``int(6.3 / 0.1) == 62`` counts and the device reports 6.2: the
    truncated count lands one step nearer zero than the command, in
    either sign. A device whose own grid is one declared step coarser
    lands there too. A report within one step of the command is
    therefore the command or its truncated neighbour, and a report
    further away is a lost write.
    OFFSET_MATCH_TOLERANCE_K is the floor: it covers devices that report
    no usable step and those whose declared step is finer than the grid
    they actually report on.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    entity_id : str
        Entity ID of the TRV whose offset step decides the tolerance

    Returns
    -------
    float
        Tolerance in Kelvin for an offset comparison
    """
    step = convert_to_float(
        str(self.real_trvs[entity_id].local_calibration_step),
        self.device_name,
        "offset_match_tolerance()",
    )
    if step is None or step <= 0:
        return OFFSET_MATCH_TOLERANCE_K
    # Slack against float noise when the difference is exactly one step.
    return max(OFFSET_MATCH_TOLERANCE_K, step + 1e-6)


def offset_holds(
    self: BetterThermostat, entity_id: str, commanded: float, reported: float
) -> bool:
    """Whether a TRV that reports ``reported`` holds the offset ``commanded``.

    Both are in Kelvin and in one convention, Better Thermostat's or the
    device's.
    """
    return abs(commanded - reported) <= offset_match_tolerance(self, entity_id)


def reported_device_offset(state: State | None) -> float | None:
    """Return the offset a calibration entity reports, in the device's convention.

    A reserved value is no offset; the write path reads it as 0 and so does
    every comparison with a written offset. None when the entity reports
    nothing readable.
    """
    if not state_is_live(state):
        return None
    try:
        reading = published_reading(state)
    except ValueError:
        return None
    return 0.0 if reading is None else reading


def diverging_offset(self: BetterThermostat, trv: Trv) -> float | None:
    """Return the offset a TRV reports when it is not the one on record.

    Compared only once the device has confirmed the last write or the wait
    for it is over; an in-flight write is no divergence.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    trv : Trv
        The TRV to read

    Returns
    -------
    float or None
        The reported offset in Kelvin, in Better Thermostat's convention.
        None when it matches ``last_calibration``, when a write is in flight, or
        when the TRV has no calibration entity with a readable offset.
    """
    if not trv.capabilities().supports_offset_write:
        return None
    if trv.calibration is not CalibrationOutput.LOCAL_BASED:
        # Only the offset calibration commands an offset; any other TRV's
        # offset is the device's own and no control cycle writes to it.
        return None
    if trv.local_temperature_calibration_entity is None:
        # Service-call ecosystems have no readable calibration entity;
        # divergence is only verifiable through one.
        return None
    if trv.calibration_received is not True:
        return None
    device_offset = reported_device_offset(
        self.hass.states.get(trv.local_temperature_calibration_entity)
    )
    if device_offset is None or not math.isfinite(device_offset):
        return None
    reported = offset_from_device(self, trv.entity_id, device_offset)
    if offset_holds(self, trv.entity_id, trv.last_calibration, reported):
        return None
    return reported


def reading_awaits_offset(self: BetterThermostat, trv: Trv) -> bool:
    """Whether the TRV's reading may still lack the offset its entity reports.

    The two arrive in separate reports, up to minutes apart. Until a reading
    follows the offset, the one held contains the offset before it.

    Parameters
    ----------
    self : BetterThermostat
        The Better Thermostat climate entity instance
    trv : Trv
        The TRV whose offset is not the one on record

    Returns
    -------
    bool
        True while a reading that contains the reported offset is outstanding
        and ``READING_FOLLOWS_OFFSET_TIMEOUT_SECONDS`` have not passed, and
        while the debounce holds back a newer reading than the one stored.
    """
    if trv.local_temperature_calibration_entity is None:
        return False
    state = self.hass.states.get(trv.local_temperature_calibration_entity)
    if state is None:
        return False
    if trv.internal_reread_pending:
        return True
    changed = state.last_changed
    if dt_util.utcnow() - changed >= timedelta(
        seconds=READING_FOLLOWS_OFFSET_TIMEOUT_SECONDS
    ):
        return False
    last_reading = trv.internal_temperature_reported
    return last_reading is None or last_reading < changed - timedelta(
        seconds=SAME_REPORT_SECONDS
    )
