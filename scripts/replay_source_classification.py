r"""Replay an exported Home Assistant history through the source classification.

Export the history of the disturbance sensor and the climate entity of one
room with the REST endpoint ``/api/history/period``, then run from the
repository root:

    uv run python -m scripts.replay_source_classification history.json \
        --disturbance sensor.room_mpc_v2_disturbance --climate climate.room \
        --outdoor sensor.outdoor_temperature --insulation sensor.room_insulation

The command runs one control cycle every 5 minutes through
``AnomalyEvidenceTracker``, each with the readings recorded last: the
disturbance, and from the climate entity the valve opening, the room
temperature, the learned cooling rate and the open contacts. It prints, for
the heat source and for the loss flag, the switches and the switches per day.

A heat source needs the room to cool less than its passive rate. The
thermostat takes that rate from the room's learned time constant and the
outdoor temperature. Name the insulation sensor, which records the time
constant, with ``--insulation`` and the outdoor sensor with ``--outdoor``.
Without them the learned cooling rate of the climate entity stands alone, as
in a thermostat that has learned no time constant.

The valve opening is the climate entity's ``mpc_v2_group_valve_percent``
attribute when it is recorded. It is a telemetry attribute the recorder
leaves out, so a real export holds none, and the heating action stands in:
``heating`` is open, ``idle`` is shut. No cycle runs while the disturbance is
``unavailable`` or ``unknown``; such rows of the other two entities are
skipped. The command reads the one file it is given, writes no file and opens
no network connection.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta
import json
import math
from pathlib import Path
import sys

from custom_components.better_thermostat.core.fsm.anomaly import AnomalyState
from custom_components.better_thermostat.core.snapshot import WorldSnapshot
from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.const import (
    ATTR_MPC_V2_GROUP_VALVE,
    ATTR_STATE_DOOR_OPEN,
    ATTR_STATE_HEAT_LOSS,
    ATTR_STATE_WINDOW_OPEN,
)
from custom_components.better_thermostat.utils.room_evidence import read_room_evidence

SECONDS_PER_DAY = 86400.0
CONTROL_CYCLE = timedelta(minutes=5)
SKIPPED_STATES = frozenset({"unavailable", "unknown"})
VALVE_ATTRIBUTE = ATTR_MPC_V2_GROUP_VALVE
TIME_CONSTANT_ATTRIBUTE = "time_constant_minutes"
OPEN_VALVE_PERCENT = 100.0
SHUT_VALVE_PERCENT = 0.0
HEATING_ACTION_VALVE_PERCENT = {
    "heating": OPEN_VALVE_PERCENT,
    "idle": SHUT_VALVE_PERCENT,
}


class ExportError(ValueError):
    """The file is no history export the command can replay."""


@dataclass(frozen=True)
class HistoryRow:
    """One recorded state of an entity, with the attributes it had then."""

    recorded_at: datetime
    state: str
    attributes: dict[str, object]


@dataclass(frozen=True)
class SwitchCount:
    """How often one sensor switched over the replayed span."""

    switches: int
    span_seconds: float

    def per_day(self) -> str:
        """Return the switches per day, or ``-`` for a span of no length."""
        if self.span_seconds <= 0.0:
            return "-"
        return f"{self.switches * SECONDS_PER_DAY / self.span_seconds:.1f}"


@dataclass(frozen=True)
class ReplayResult:
    """The switches of the two source sensors in one replayed history."""

    heat_source: SwitchCount
    loss: SwitchCount


def _parse_time(value: object, entity_id: str) -> datetime:
    if not isinstance(value, str):
        raise ExportError(f"a row of {entity_id} carries no time")
    try:
        recorded_at = datetime.fromisoformat(value)
    except ValueError:
        raise ExportError(f"a row of {entity_id} carries no ISO time: {value!r}")
    if recorded_at.tzinfo is None:
        raise ExportError(f"a row of {entity_id} carries a time without zone")
    return recorded_at


def _parse_series(series: object) -> tuple[str, list[HistoryRow]]:
    if not isinstance(series, list) or not series:
        raise ExportError("the export holds a series that is not a list of rows")
    first = series[0]
    entity_id = first.get("entity_id") if isinstance(first, dict) else None
    if not isinstance(entity_id, str):
        raise ExportError("the first row of a series names no entity_id")
    rows: list[HistoryRow] = []
    attributes: dict[str, object] = {}
    for raw in series:
        if not isinstance(raw, dict):
            raise ExportError(f"a row of {entity_id} is not an object")
        state = raw.get("state")
        if not isinstance(state, str):
            raise ExportError(f"a row of {entity_id} carries no state")
        recorded = raw.get("attributes", attributes)
        if not isinstance(recorded, dict):
            raise ExportError(
                f"a row of {entity_id} carries attributes that are no object"
            )
        attributes = recorded
        stamp = raw.get("last_updated", raw.get("last_changed"))
        rows.append(HistoryRow(_parse_time(stamp, entity_id), state, attributes))
    return entity_id, rows


def parse_export(text: str) -> dict[str, list[HistoryRow]]:
    """Return the rows of each entity in an export of ``/api/history/period``.

    Raises
    ------
    ExportError
        If ``text`` is no such export.
    """
    try:
        document = json.loads(text)
    except ValueError:
        raise ExportError("the file is not JSON")
    if not isinstance(document, list):
        raise ExportError("the file is no history export: it is not a list of series")
    return dict(_parse_series(series) for series in document)


def _number_attribute(row: HistoryRow, name: str) -> float | None:
    recorded = row.attributes.get(name)
    if isinstance(recorded, int | float) and not isinstance(recorded, bool):
        return float(recorded) if math.isfinite(recorded) else None
    return None


def _valve_percent(row: HistoryRow) -> float | None:
    if row.attributes.get(VALVE_ATTRIBUTE) is not None:
        return _number_attribute(row, VALVE_ATTRIBUTE)
    action = row.attributes.get("hvac_action")
    return HEATING_ACTION_VALVE_PERCENT.get(action) if isinstance(action, str) else None


def _number_state(row: HistoryRow, entity_id: str) -> float:
    try:
        value = float(row.state)
    except ValueError:
        raise ExportError(
            f"{entity_id} recorded a state that is no number: {row.state!r}"
        )
    if not math.isfinite(value):
        raise ExportError(
            f"{entity_id} recorded a state that is no number: {row.state!r}"
        )
    return value


@dataclass(frozen=True)
class RoomReading:
    """What the climate entity recorded of the room at one time."""

    valve_percent: float | None = None
    room_temperature: float | None = None
    heat_loss_rate: float | None = None
    contact_open: bool = False


def _room_reading(row: HistoryRow) -> RoomReading:
    return RoomReading(
        valve_percent=_valve_percent(row),
        room_temperature=_number_attribute(row, "current_temperature"),
        heat_loss_rate=_number_attribute(row, ATTR_STATE_HEAT_LOSS),
        contact_open=any(
            row.attributes.get(contact) is True
            for contact in (ATTR_STATE_WINDOW_OPEN, ATTR_STATE_DOOR_OPEN)
        ),
    )


class RecordedValues[Value]:
    """The values an entity recorded, read in time order."""

    def __init__(self, values: Sequence[tuple[datetime, Value]]) -> None:
        self._values = sorted(values, key=lambda value: value[0])
        self._next = 0

    def last_at(self, moment: datetime) -> Value | None:
        """Return the value recorded last at ``moment``, for moments in time order."""
        while self._next < len(self._values) and self._values[self._next][0] <= moment:
            self._next += 1
        return self._values[self._next - 1][1] if self._next else None


def _run_cycle(
    tracker: AnomalyEvidenceTracker,
    moment: datetime,
    now_monotonic: float,
    disturbance_kelvin_per_min: float,
    room: RoomReading,
    outdoor_temperature: float | None,
    cooling_time_constant_minutes: float | None,
) -> None:
    evidence = read_room_evidence(
        tracker,
        instance_name="replay",
        now_monotonic=now_monotonic,
        room_temperature=room.room_temperature,
        room_temperature_filtered=room.room_temperature,
        outdoor_temperature=outdoor_temperature,
        temperature_slope=0.0,
        heat_loss_rate=room.heat_loss_rate,
        cooling_time_constant_minutes=cooling_time_constant_minutes,
        trv_raw_temperatures={},
        contact_open=room.contact_open,
    )
    tracker.commit_cycle(
        WorldSnapshot(
            now=moment,
            now_monotonic=now_monotonic,
            heat_target_temperature=0.0,
            room_temperature=room.room_temperature,
            room_temperature_filtered=room.room_temperature,
            outdoor_temperature=outdoor_temperature,
            thermal_evidence=evidence.thermal,
        ),
        AnomalyState(),
        addressed_trvs=(),
        contact_open=room.contact_open,
    )
    tracker.record_mpc_v2_diagnostics(
        now_monotonic=now_monotonic,
        room_temperature_hat=0.0,
        radiator_temperature_hat=0.0,
        disturbance_kelvin_per_min=disturbance_kelvin_per_min,
        disturbance_at_bound=False,
        normalised_innovation=0.0,
        room_time_constant_minutes=0.0,
        k_rad_room_per_min=0.0,
        k_loss_per_min=0.0,
        learning_held=False,
        commanded_valve_percent=room.valve_percent,
        room_temperature=room.room_temperature,
        contact_open=room.contact_open,
    )


def replay(
    rows_by_entity: dict[str, list[HistoryRow]],
    disturbance_entity_id: str,
    climate_entity_id: str,
    outdoor_entity_id: str | None = None,
    insulation_entity_id: str | None = None,
) -> ReplayResult:
    """Run the recorded readings through the tracker and count the switches.

    Raises
    ------
    ExportError
        If one of the entities has no rows in the export.
    """
    for entity_id in (
        disturbance_entity_id,
        climate_entity_id,
        outdoor_entity_id,
        insulation_entity_id,
    ):
        if entity_id is not None and entity_id not in rows_by_entity:
            raise ExportError(f"the export holds no rows of {entity_id}")
    recorded_disturbances = [
        (
            row.recorded_at,
            None
            if row.state in SKIPPED_STATES
            else _number_state(row, disturbance_entity_id),
        )
        for row in rows_by_entity[disturbance_entity_id]
    ]
    available_at = [
        moment for moment, value in recorded_disturbances if value is not None
    ]
    if not available_at:
        raise ExportError(
            f"the export holds no recorded value of {disturbance_entity_id}"
        )
    disturbances = RecordedValues(recorded_disturbances)
    rooms = RecordedValues(
        [
            (row.recorded_at, _room_reading(row))
            for row in rows_by_entity[climate_entity_id]
            if row.state not in SKIPPED_STATES
        ]
    )
    outdoor_temperatures = RecordedValues(
        [
            (row.recorded_at, _number_state(row, outdoor_entity_id))
            for row in rows_by_entity[outdoor_entity_id]
            if row.state not in SKIPPED_STATES
        ]
        if outdoor_entity_id is not None
        else []
    )
    time_constants = RecordedValues(
        [
            (row.recorded_at, _number_attribute(row, TIME_CONSTANT_ATTRIBUTE))
            for row in rows_by_entity[insulation_entity_id]
            if row.state not in SKIPPED_STATES
        ]
        if insulation_entity_id is not None
        else []
    )
    start, end = min(available_at), max(available_at)

    tracker = AnomalyEvidenceTracker()
    heat_source = tracker.heat_source_strength
    loss = tracker.cool_source_active
    heat_source_switches = 0
    loss_switches = 0
    moment = start
    while moment <= end:
        disturbance = disturbances.last_at(moment)
        if disturbance is not None:
            _run_cycle(
                tracker,
                moment,
                (moment - start).total_seconds(),
                disturbance,
                rooms.last_at(moment) or RoomReading(),
                outdoor_temperatures.last_at(moment),
                time_constants.last_at(moment),
            )
        if tracker.heat_source_strength != heat_source:
            heat_source = tracker.heat_source_strength
            heat_source_switches += 1
        if tracker.cool_source_active != loss:
            loss = tracker.cool_source_active
            loss_switches += 1
        moment += CONTROL_CYCLE

    span_seconds = (end - start).total_seconds()
    return ReplayResult(
        heat_source=SwitchCount(heat_source_switches, span_seconds),
        loss=SwitchCount(loss_switches, span_seconds),
    )


def report(result: ReplayResult) -> list[str]:
    """Return the lines the command prints for ``result``."""
    return [
        f"{name}: {count.switches} switches, {count.per_day()} per day"
        for name, count in (("heat source", result.heat_source), ("loss", result.loss))
    ]


def main(argv: Sequence[str] | None = None) -> int:
    """Run the command and return its exit code."""
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("export", type=Path, help="history export of one room")
    parser.add_argument("--disturbance", required=True, help="disturbance sensor id")
    parser.add_argument("--climate", required=True, help="climate entity id")
    parser.add_argument("--outdoor", help="outdoor temperature sensor id")
    parser.add_argument("--insulation", help="insulation sensor id")
    arguments = parser.parse_args(argv)
    try:
        text = arguments.export.read_text(encoding="utf-8")
    except OSError as error:
        print(
            f"replay: cannot read {arguments.export}: {error.strerror}", file=sys.stderr
        )
        return 1
    except UnicodeDecodeError:
        print(f"replay: {arguments.export} is not UTF-8 text", file=sys.stderr)
        return 1
    try:
        result = replay(
            parse_export(text),
            arguments.disturbance,
            arguments.climate,
            arguments.outdoor,
            arguments.insulation,
        )
    except ExportError as error:
        print(f"replay: {error}", file=sys.stderr)
        return 1
    print("\n".join(report(result)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
