"""Hold the valve positions and offsets a TRV reports against its write log.

On most integrations a TRV reports both through entities of its own, so the
report does not come with the state of its climate entity. What is heard here
goes into the write log and nowhere else: it requests no control cycle, writes
nothing to a device and changes nothing a decision reads.
"""

from __future__ import annotations

from collections.abc import Callable, Sequence
from typing import TYPE_CHECKING, Final

from homeassistant.core import (
    Event,
    EventStateChangedData,
    EventStateReportedData,
    State,
    callback,
)
from homeassistant.helpers.event import (
    async_track_state_change_event,
    async_track_state_report_event,
)
from homeassistant.util import dt as dt_util

from custom_components.better_thermostat.adapters.types import OffsetOnClimateAdapter
from custom_components.better_thermostat.core.write_log import LoggedChannel
from custom_components.better_thermostat.model_fixes.model_quirks import (
    single_valve_write_readings,
)
from custom_components.better_thermostat.model_fixes.types import ValveReading
from custom_components.better_thermostat.utils.held_offset import (
    offset_holds,
    reported_device_offset,
)
from custom_components.better_thermostat.utils.helpers import (
    device_released,
    state_is_assumed,
    state_is_live,
)
from custom_components.better_thermostat.utils.valve_readback import (
    ValveReadback,
    adopted_valve_readings,
    compare_valve_readings,
)

if TYPE_CHECKING:
    from custom_components.better_thermostat.climate import BetterThermostat
    from custom_components.better_thermostat.trv import Trv

VALVE_CHANNELS: Final[tuple[LoggedChannel, ...]] = ("valve override", "valve adapter")


class ChannelReports:
    """The reports of the entities one TRV shows its valve and its offset on.

    Which entities these are can change while the thermostat runs: one is
    adopted late, or a model quirk finds another number on the device. They
    are therefore looked up again before every write, so the report that
    answers a write is heard wherever it arrives. A TRV that is sent the value
    it already holds answers with an unchanged state, so those count too.

    A changed climate entity is heard elsewhere, see :func:`note_offset_on_climate`.
    Its unchanged reports are heard here, for a TRV that shows its offset on it.
    """

    def __init__(self, thermostat: BetterThermostat, trv: Trv) -> None:
        """Follow the writes of ``trv``, and no entity before the first look."""
        self._thermostat = thermostat
        self._trv = trv
        self._valve_entities: frozenset[str] = frozenset()
        self._offset_entity: str | None = None
        self._offset_climate: str | None = None
        self._subscriptions: list[Callable[[], None]] = []
        trv.write_log.before_write = self.follow

    @callback
    def follow(self) -> None:
        """Listen to the entities the TRV reports through by now."""
        valve_entities = self._reporting_valve_entities()
        offset_entity = self._trv.local_temperature_calibration_entity
        offset_climate = (
            self._trv.entity_id
            if isinstance(self._trv.adapter, OffsetOnClimateAdapter)
            else None
        )
        if (valve_entities, offset_entity, offset_climate) == (
            self._valve_entities,
            self._offset_entity,
            self._offset_climate,
        ):
            return
        self._end_subscriptions()
        self._valve_entities = valve_entities
        self._offset_entity = offset_entity
        self._offset_climate = offset_climate
        hass = self._thermostat.hass
        watched = valve_entities | ({offset_entity} if offset_entity else set())
        if watched:
            self._subscriptions = [
                async_track_state_change_event(hass, watched, self._note_report),
                async_track_state_report_event(hass, watched, self._note_report),
            ]
        if offset_climate:
            self._subscriptions.append(
                async_track_state_report_event(
                    hass, offset_climate, self._note_unchanged_climate
                )
            )

    @callback
    def stop(self) -> None:
        """Listen to nothing any more, whatever is still written."""
        self._trv.write_log.before_write = None
        self._end_subscriptions()

    def _end_subscriptions(self) -> None:
        while self._subscriptions:
            self._subscriptions.pop()()

    def _reporting_valve_entities(self) -> frozenset[str]:
        trv = self._trv
        written_by_quirk = single_valve_write_readings(
            self._thermostat, trv.entity_id, 0
        )
        reporting = {
            reading.state.entity_id
            for reading in written_by_quirk or ()
            if reading.state is not None
        }
        if trv.valve_position_entity and trv.valve_position_writable is True:
            reporting.add(trv.valve_position_entity)
        return frozenset(reporting)

    def _valve_readings(
        self, channel: LoggedChannel, percent: int
    ) -> Sequence[ValveReading]:
        """Return the entities a write of ``percent`` on ``channel`` sets."""
        if channel == "valve override":
            readings = single_valve_write_readings(
                self._thermostat, self._trv.entity_id, percent
            )
            if readings is not None:
                return readings
        return adopted_valve_readings(self._thermostat.hass, self._trv, percent)

    @callback
    def _note_report(
        self, event: Event[EventStateChangedData] | Event[EventStateReportedData]
    ) -> None:
        if device_released(self._thermostat, self._trv.entity_id):
            return
        if event.data["entity_id"] in self._valve_entities:
            self._confirm_valve()
        if event.data["entity_id"] == self._offset_entity:
            state = event.data["new_state"]
            confirm_offset(
                self._thermostat, self._trv, state, reported_device_offset(state)
            )

    @callback
    def _note_unchanged_climate(self, event: Event[EventStateReportedData]) -> None:
        if not device_released(self._thermostat, self._trv.entity_id):
            note_offset_on_climate(self._thermostat, self._trv, event.data["new_state"])

    def _confirm_valve(self) -> None:
        log = self._trv.write_log
        channel = log.latest_written(VALVE_CHANNELS)
        percent = None if channel is None else log.last_written(channel)
        if channel is None or not isinstance(percent, int | float):
            return
        readings = self._valve_readings(channel, round(percent))
        if compare_valve_readings(self._trv, readings) is ValveReadback.HOLDS:
            log.confirm(channel, dt_util.now())


def note_offset_on_climate(self: BetterThermostat, trv: Trv, state: State) -> None:
    """Hold the offset a climate entity shows against the one last written.

    For an ecosystem without an offset entity, such as Tado and deCONZ.
    """
    if not isinstance(trv.adapter, OffsetOnClimateAdapter) or not state_is_live(state):
        return
    try:
        reported = trv.adapter.offset_on_climate(state)
    except ValueError:
        return
    confirm_offset(self, trv, state, reported)


def confirm_offset(
    self: BetterThermostat, trv: Trv, state: State | None, reported: float | None
) -> None:
    """Confirm the offset last written when the TRV reports it.

    The log holds the offset as the device takes it, so ``reported`` is
    compared in the device's convention. An assumed state only repeats the
    write.
    """
    written = trv.write_log.last_written("offset")
    if (
        reported is not None
        and isinstance(written, int | float)
        and not state_is_assumed(state)
        and offset_holds(self, trv.entity_id, written, reported)
    ):
        trv.write_log.confirm("offset", dt_util.now())
