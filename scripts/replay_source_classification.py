r"""Replay an exported Home Assistant history through the source classification.

Export the history of the disturbance sensor and the climate entity of one
room with the REST endpoint ``/api/history/period``, then run from the
repository root:

    uv run python -m scripts.replay_source_classification history.json \
        --disturbance sensor.room_mpc_v2_disturbance --climate climate.room

The command feeds each recorded disturbance, in time order and with the
recorded time steps, through ``AnomalyEvidenceTracker`` together with the
valve opening the climate entity recorded at that time. It prints, for the
heat source and for the loss flag, the switches and the switches per day.

The valve opening is the climate entity's ``mpc_v2_group_valve_percent``
attribute when it is recorded. It is a telemetry attribute the recorder
leaves out, so a real export holds none, and the heating action stands in:
``heating`` is open, ``idle`` is shut. Rows whose state is ``unavailable`` or ``unknown`` are
skipped. The command reads the one file it is given, writes no file and opens
no network connection.
"""

from __future__ import annotations

import argparse
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime
import json
import math
from pathlib import Path
import sys

from custom_components.better_thermostat.utils.anomaly_evidence import (
    AnomalyEvidenceTracker,
)
from custom_components.better_thermostat.utils.const import ATTR_MPC_V2_GROUP_VALVE

SECONDS_PER_DAY = 86400.0
SKIPPED_STATES = frozenset({"unavailable", "unknown"})
VALVE_ATTRIBUTE = ATTR_MPC_V2_GROUP_VALVE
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


def _valve_percent(row: HistoryRow) -> float | None:
    recorded = row.attributes.get(VALVE_ATTRIBUTE)
    if isinstance(recorded, int | float) and not isinstance(recorded, bool):
        return float(recorded) if math.isfinite(recorded) else None
    action = row.attributes.get("hvac_action")
    return HEATING_ACTION_VALVE_PERCENT.get(action) if isinstance(action, str) else None


def _disturbance(row: HistoryRow, entity_id: str) -> float:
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


def _record(
    tracker: AnomalyEvidenceTracker,
    now_monotonic: float,
    disturbance_kelvin_per_min: float,
    commanded_valve_percent: float | None,
) -> None:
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
        commanded_valve_percent=commanded_valve_percent,
    )


def replay(
    rows_by_entity: dict[str, list[HistoryRow]],
    disturbance_entity_id: str,
    climate_entity_id: str,
) -> ReplayResult:
    """Feed the recorded disturbance through the tracker and count the switches.

    Raises
    ------
    ExportError
        If one of the two entities has no rows in the export.
    """
    for entity_id in (disturbance_entity_id, climate_entity_id):
        if entity_id not in rows_by_entity:
            raise ExportError(f"the export holds no rows of {entity_id}")
    disturbance_rows = [
        row
        for row in rows_by_entity[disturbance_entity_id]
        if row.state not in SKIPPED_STATES
    ]
    if not disturbance_rows:
        raise ExportError(
            f"the export holds no recorded value of {disturbance_entity_id}"
        )
    climate_rows = sorted(
        (
            row
            for row in rows_by_entity[climate_entity_id]
            if row.state not in SKIPPED_STATES
        ),
        key=lambda row: row.recorded_at,
    )
    disturbance_rows.sort(key=lambda row: row.recorded_at)
    start = disturbance_rows[0].recorded_at

    tracker = AnomalyEvidenceTracker()
    heat_source = tracker.heat_source_strength
    loss = tracker.cool_source_active
    heat_source_switches = 0
    loss_switches = 0
    valve_percent: float | None = None
    next_climate = 0
    for row in disturbance_rows:
        while (
            next_climate < len(climate_rows)
            and climate_rows[next_climate].recorded_at <= row.recorded_at
        ):
            valve_percent = _valve_percent(climate_rows[next_climate])
            next_climate += 1
        _record(
            tracker,
            (row.recorded_at - start).total_seconds(),
            _disturbance(row, disturbance_entity_id),
            valve_percent,
        )
        if tracker.heat_source_strength != heat_source:
            heat_source = tracker.heat_source_strength
            heat_source_switches += 1
        if tracker.cool_source_active != loss:
            loss = tracker.cool_source_active
            loss_switches += 1

    span_seconds = (disturbance_rows[-1].recorded_at - start).total_seconds()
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
        result = replay(parse_export(text), arguments.disturbance, arguments.climate)
    except ExportError as error:
        print(f"replay: {error}", file=sys.stderr)
        return 1
    print("\n".join(report(result)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
