r"""Judge a device test from the diagnostics download of its room.

Run it from the repository root with the download and what the tester typed in:

    uv run python -m scripts.judge_device_test download.json \
        --trv climate.living_room --firmware 22190930 \
        --disconnected-from "2027-01-05 14:00" \
        --disconnected-until "2027-01-05 14:30" \
        --issue https://github.com/KartoffelToby/better_thermostat/issues/1234

It prints each value of the device test beside its limit, the result, and on a
pass the record for ``website/src/data/devices.yaml``. The exit code is 0 for
passed, 1 for failed and 3 for cannot be judged; 2 is a wrong argument.

A time without an offset is a reading of the clock at the tester's home: it takes
the offset of the entry in the write log that lies closest to it.

The download comes from a stranger. It is parsed once into typed values, and only
these are judged. What is malformed or missing cannot be judged and is never a
pass. The command reads that file and the names the device list uses, writes no
file and opens no address.
"""

from __future__ import annotations

import argparse
from collections import Counter
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass, replace
from datetime import UTC, date, datetime, timedelta
from enum import Enum, StrEnum
from itertools import pairwise
import json
import math
from pathlib import Path
import re
import stat
import sys
from typing import Final

from custom_components.better_thermostat.adapters.deconz import OFFSET_STEP
from custom_components.better_thermostat.core.trv_status import TrvStatus
from custom_components.better_thermostat.core.write_log import LoggedChannel, WriteEvent
from custom_components.better_thermostat.events.channel_reports import VALVE_CHANNELS
from custom_components.better_thermostat.utils.calibration.modes import (
    CalibrationOutput,
)
from custom_components.better_thermostat.utils.controlling import (
    WRITE_CONFIRM_TIMEOUT_S,
)
from custom_components.better_thermostat.utils.valve_readback import (
    VALVE_MATCH_TOLERANCE_PERCENT,
)

MAX_DOWNLOAD_MIB: Final = 10
MAX_LINE_LENGTH: Final = 1000
# A record line stays below the line length with every character escaped.
MAX_FIRMWARE_LENGTH: Final = 80
MAX_WRITES_COUNTED: Final = 1_000_000
MAX_LOGGED_VALUE: Final = 1000
# The write log came to Better Thermostat on 22 December 2026.
FIRST_DAY_WITH_A_LOG: Final = date(2026, 12, 1)
TIME_TO_REPORT: Final = timedelta(seconds=WRITE_CONFIRM_TIMEOUT_S)
MIN_VERSION: Final = (2, 1, 0)
MIN_RECORDED_DAYS: Final = 7
MIN_DISCONNECTION: Final = timedelta(minutes=10)

REGULATING_CHANNELS: Final[Mapping[CalibrationOutput, tuple[LoggedChannel, ...]]] = {
    CalibrationOutput.TARGET_TEMP_BASED: ("temperature",),
    CalibrationOutput.LOCAL_BASED: ("offset",),
    CalibrationOutput.DIRECT_VALVE_BASED: VALVE_CHANNELS,
}
CHANNEL_NAMES: Final[Mapping[CalibrationOutput, str]] = {
    CalibrationOutput.TARGET_TEMP_BASED: "setpoint",
    CalibrationOutput.LOCAL_BASED: "offset",
    CalibrationOutput.DIRECT_VALVE_BASED: "valve",
}
VOCABULARY: Final = (
    Path(__file__).resolve().parents[1] / "website/src/data/device-vocabulary.json"
)
TOLERANCES: Final[Mapping[CalibrationOutput, str]] = {
    CalibrationOutput.LOCAL_BASED: (
        "An offset that moves by one step of the TRV, on deCONZ"
        f" {OFFSET_STEP:g} K, is confirmed by a report of the old offset too."
    ),
    CalibrationOutput.DIRECT_VALVE_BASED: (
        "A valve write that moves the valve by less than"
        f" {VALVE_MATCH_TOLERANCE_PERCENT:g} % of its range is confirmed by a report of"
        " the old position too."
    ),
}
ISSUE_LINK: Final = re.compile(
    r"https://github\.com/KartoffelToby/better_thermostat/issues/[1-9][0-9]{0,9}"
)
# The schema of the device list refuses it, so it cannot go online.
ISSUE_PLACEHOLDER: Final = "[[PLACEHOLDER: link to the issue with the download]]"
VERSION: Final = re.compile(
    r"[0-9]{1,4}\.[0-9]{1,4}\.[0-9]{1,4}(?:[-+.A-Za-z][-+.0-9A-Za-z]{0,40})?"
)


class Verdict(Enum):
    """What a check, or the whole device test, came to."""

    PASSED = "passed"
    FAILED = "failed"
    CANNOT_BE_JUDGED = "cannot be judged"


EXIT_CODES: Final[Mapping[Verdict, int]] = {
    Verdict.PASSED: 0,
    Verdict.FAILED: 1,
    Verdict.CANNOT_BE_JUDGED: 3,
}


class CannotBeJudgedError(Exception):
    """The download gives no answer; the message says why."""


class NoLimit(Enum):
    """The state of a limit nobody has set: a value cannot be held against it."""

    NOT_SET = "not set"


type Limit = float | NoLimit


@dataclass(frozen=True, kw_only=True)
class Limits:
    """The limits a device is held against. A value on its limit passes."""

    min_confirmed_writes_percent: Limit
    max_failed_writes_percent: Limit
    max_writes_per_day: Limit


LIMITS: Final = Limits(
    min_confirmed_writes_percent=NoLimit.NOT_SET,
    max_failed_writes_percent=NoLimit.NOT_SET,
    max_writes_per_day=NoLimit.NOT_SET,
)


@dataclass(frozen=True)
class Check:
    """One measured value beside its limit, and why it cannot be judged."""

    name: str
    value: str
    limit: str
    verdict: Verdict
    reason: str | None = None


@dataclass(frozen=True)
class Share:
    """A part of a whole, judged as it is and rounded for the output only."""

    part: int
    whole: int

    @property
    def percent(self) -> float:
        """Return the share as it is judged."""
        return 100 * self.part / self.whole

    @property
    def rounded_down(self) -> float:
        """Return the percentage with one decimal, never above the share."""
        return 1000 * self.part // self.whole / 10

    @property
    def rounded_up(self) -> float:
        """Return the percentage with one decimal, never below the share."""
        return -(-1000 * self.part // self.whole) / 10


@dataclass(frozen=True)
class DayCount:
    """What one channel wrote on one day."""

    writes: int
    failed: int


@dataclass(frozen=True)
class LoggedEntry:
    """One entry of the write log: a run of equal writes, or a report.

    ``confirmed_at`` is the latest confirmation of the run. The times between the
    first and the last write, and between both confirmations, are not in the log.
    """

    event: WriteEvent
    value: float
    first_at: datetime
    last_at: datetime
    count: int
    first_confirmed_at: datetime | None
    confirmed_at: datetime | None

    def answered_after(self, moment: datetime) -> bool:
        """Return whether the TRV confirmed a write that went out after ``moment``.

        The write log takes a second confirmation only after another write, so
        there was a write between two of them.
        """
        if self.first_confirmed_at is None or self.confirmed_at is None:
            return False
        if self.confirmed_at <= moment:
            return False
        return (
            self.first_at > moment
            or moment < self.last_at <= self.confirmed_at
            or moment < self.first_confirmed_at < self.confirmed_at
        )


@dataclass(frozen=True)
class RecordedTrv:
    """What the download says about the tested TRV."""

    entity_id: str
    model: str
    integration: str
    shown_firmware: str | None
    calibration: CalibrationOutput
    status: TrvStatus
    better_thermostat_version: str
    home_assistant_version: str
    days: Mapping[str, Mapping[date, DayCount]]
    writes: Sequence[LoggedEntry]
    room_distances: Sequence[float]

    @property
    def regulating_days(self) -> Mapping[date, int]:
        """Return the writes of each day on the regulating channel."""
        writes: Counter[date] = Counter()
        for name in REGULATING_CHANNELS[self.calibration]:
            for day, count in self.days.get(name, {}).items():
                writes[day] += count.writes
        return writes


@dataclass(frozen=True)
class Disconnection:
    """When the TRV was off the network, as the tester noted it."""

    start: datetime
    end: datetime


@dataclass(frozen=True)
class Tester:
    """What the tester and the maintainer typed in."""

    firmware: str
    disconnection: Disconnection
    issue: str


@dataclass(frozen=True)
class Recovery:
    """Whether the TRV took a write after it was off the network.

    ``confirmed`` is None when the download does not tell, and ``unknown`` then
    says why.
    """

    confirmed: bool | None
    unknown: str | None = None


@dataclass(frozen=True)
class Measured:
    """The values of the device test.

    ``counted_writes`` leaves out what was sent during the disconnection.
    """

    first_day: date
    last_day: date
    counted_writes: Sequence[LoggedEntry]
    confirmed_writes: Share
    failed_writes: Share
    writes_per_day: int
    recovery: Recovery
    status: TrvStatus

    @property
    def recorded_days(self) -> int:
        """Return the calendar days from the first to the last recorded one."""
        return (self.last_day - self.first_day).days + 1


def _vocabulary(kind: str) -> dict[str, str]:
    """Return the names the device list has for its integrations or calibrations."""
    vocabulary: dict[str, dict[str, str]] = json.loads(
        VOCABULARY.read_text(encoding="utf-8")
    )
    return vocabulary[kind]


def _without_double_keys(pairs: list[tuple[str, object]]) -> dict[str, object]:
    fields: dict[str, object] = {}
    for key, value in pairs:
        if key in fields:
            raise CannotBeJudgedError(f"The download names {key} twice in one object")
        fields[key] = value
    return fields


def _refuse_number(text: str) -> object:
    raise CannotBeJudgedError(f"The download holds {text}, which is no JSON number")


def _finite(text: str) -> object:
    number = float(text)
    return number if math.isfinite(number) else _refuse_number(text)


def _parse(text: str) -> object:
    """Return a JSON text as plain values, and refuse one that is ambiguous."""
    try:
        return json.loads(
            text,
            object_pairs_hook=_without_double_keys,
            parse_constant=_refuse_number,
            parse_float=_finite,
        )
    except RecursionError:
        raise CannotBeJudgedError("The download is nested too deeply")
    except ValueError:
        raise CannotBeJudgedError("The download is not JSON")


def _read_file(path: Path) -> str:
    """Return the text of a file, whose size is looked at before it is opened."""
    max_bytes = MAX_DOWNLOAD_MIB * 1024 * 1024
    try:
        facts = path.stat()
        if not stat.S_ISREG(facts.st_mode):
            raise CannotBeJudgedError("The download is not a file")
        if facts.st_size > max_bytes:
            raise CannotBeJudgedError(
                f"The download is larger than {MAX_DOWNLOAD_MIB} MiB"
            )
        with path.open("rb") as file:
            return file.read(max_bytes).decode("utf-8")
    except UnicodeDecodeError:
        raise CannotBeJudgedError("The download is not UTF-8 text")
    except OSError as error:
        raise CannotBeJudgedError(f"The download cannot be read: {error.strerror}")
    except ValueError:
        raise CannotBeJudgedError("The download cannot be read: no file has this name")


def _object(value: object, place: str) -> dict[str, object]:
    if not isinstance(value, dict):
        raise CannotBeJudgedError(f"{place} is not an object")
    return value


def _list(value: object, place: str) -> list[object]:
    if not isinstance(value, list):
        raise CannotBeJudgedError(f"{place} is not a list")
    return value


def _text(value: object, place: str) -> str:
    if not isinstance(value, str):
        raise CannotBeJudgedError(f"{place} is not a text")
    return value


def _member[Member: StrEnum](kind: type[Member], value: object, place: str) -> Member:
    if not isinstance(value, str) or value not in kind:
        raise CannotBeJudgedError(f"{place} is none of {', '.join(kind)}")
    return kind(value)


def _count(value: object, place: str, minimum: int) -> int:
    if (
        isinstance(value, bool)
        or not isinstance(value, int)
        or not minimum <= value <= MAX_WRITES_COUNTED
    ):
        raise CannotBeJudgedError(f"{place} is not a count of {minimum} or more")
    return value


def _logged_value(value: object, place: str) -> float:
    if (
        isinstance(value, bool)
        or not isinstance(value, int | float)
        or not -MAX_LOGGED_VALUE <= value <= MAX_LOGGED_VALUE
    ):
        raise CannotBeJudgedError(f"{place} is not a value a TRV takes")
    return value


def _can_be_logged(day: date) -> bool:
    """Return whether the write log can hold a day, one day of clock error included."""
    return FIRST_DAY_WITH_A_LOG <= day <= datetime.now(UTC).date() + timedelta(days=1)


def _moment(value: object, place: str) -> datetime:
    try:
        moment = datetime.fromisoformat(_text(value, place))
    except ValueError:
        raise CannotBeJudgedError(f"{place} is not a time")
    if moment.tzinfo is None or not _can_be_logged(moment.date()):
        raise CannotBeJudgedError(
            f"{place} is not a time with an offset between {FIRST_DAY_WITH_A_LOG}"
            " and today"
        )
    return moment


def _moment_or_none(value: object, place: str) -> datetime | None:
    return None if value is None else _moment(value, place)


def _read_entry(value: object, place: str) -> LoggedEntry:
    entry = _object(value, place)
    first_at = _moment(entry.get("first_at"), f"{place}.first_at")
    last_at = _moment(entry.get("last_at", first_at.isoformat()), f"{place}.last_at")
    confirmed_at = _moment_or_none(entry.get("confirmed_at"), f"{place}.confirmed_at")
    last_confirmed_at = _moment_or_none(
        entry.get("last_confirmed_at"), f"{place}.last_confirmed_at"
    )
    if (
        last_at < first_at
        or (confirmed_at is not None and confirmed_at < first_at)
        or (
            last_confirmed_at is not None
            and (confirmed_at is None or last_confirmed_at < confirmed_at)
        )
    ):
        raise CannotBeJudgedError(f"The times of {place} contradict each other")
    return LoggedEntry(
        event=_member(WriteEvent, entry.get("event"), f"{place}.event"),
        value=_logged_value(entry.get("value"), f"{place}.value"),
        first_at=first_at,
        last_at=last_at,
        count=_count(entry.get("count", 1), f"{place}.count", 1),
        first_confirmed_at=confirmed_at,
        confirmed_at=last_confirmed_at or confirmed_at,
    )


def _read_entries(value: object, place: str) -> list[LoggedEntry]:
    entries = [
        _read_entry(entry, f"{place}[{index}]")
        for index, entry in enumerate(_list(value, place))
    ]
    if any(later.first_at < entry.last_at for entry, later in pairwise(entries)):
        raise CannotBeJudgedError(f"{place} is not in the order of time")
    return entries


def _read_day(value: str, place: str) -> date:
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise CannotBeJudgedError(f"{place} is not a day")
    if day.isoformat() != value or not _can_be_logged(day):
        raise CannotBeJudgedError(
            f"{place} is not a day between {FIRST_DAY_WITH_A_LOG} and today"
        )
    return day


def _read_days(value: object, place: str) -> dict[date, DayCount]:
    days: dict[date, DayCount] = {}
    for name, counted in _object(value, place).items():
        day = f"{place}.{name}"
        count = _object(counted, day)
        writes = _count(count.get("writes"), f"{day}.writes", 1)
        failed = _count(count.get("failed"), f"{day}.failed", 0)
        if failed > writes:
            raise CannotBeJudgedError(f"{day} counts more failed writes than writes")
        days[_read_day(name, day)] = DayCount(writes, failed)
    return days


def _temperature(value: object) -> float | None:
    """Return a room temperature in °C, or None for anything else."""
    if isinstance(value, bool) or not isinstance(value, int | float):
        return None
    return value if -50 <= value <= 100 else None


def _read_room_distances(flight_recorder: object) -> list[float]:
    """Return how far the room was from its target at the last control decisions.

    It is information and no evidence, so what cannot be read is left out.
    """
    distances: list[float] = []
    for decision in flight_recorder if isinstance(flight_recorder, list) else []:
        snapshot = decision.get("snapshot") if isinstance(decision, dict) else None
        if not isinstance(snapshot, dict) or snapshot.get("hvac_mode") == "off":
            continue
        target = _temperature(snapshot.get("heat_target_temperature"))
        room = _temperature(snapshot.get("room_temperature"))
        if target is not None and room is not None:
            distances.append(abs(room - target))
    return distances


def _is_write(entry: LoggedEntry) -> bool:
    """Return whether an entry is a write that ended or that the TRV confirmed."""
    if entry.event is WriteEvent.PENDING:
        return entry.confirmed_at is not None
    return entry.event is not WriteEvent.REPORTED


def _read_version(versions: Mapping[str, object], product: str) -> str:
    place = f"data.versions.{product}"
    version = _text(versions.get(product), place)
    if VERSION.fullmatch(version) is None:
        raise CannotBeJudgedError(f"{place} is not a version")
    return version


def _refuse_old_version(version: str) -> None:
    """Refuse a version without a write log. A pre-release counts as its release."""
    release = tuple(int(number) for number in re.findall("[0-9]+", version)[:3])
    if release < MIN_VERSION:
        raise CannotBeJudgedError(
            f"Better Thermostat {version} is too old: a device test needs"
            f" {'.'.join(str(number) for number in MIN_VERSION)} or newer"
        )


def _model_of(trv: object) -> str:
    model = trv.get("model") if isinstance(trv, dict) else None
    return model if isinstance(model, str) else "no model"


def _choose_trv(trvs: Mapping[str, object], chosen: str | None) -> str:
    """Return the entity ID of the tested TRV, chosen when the room has several."""
    if not trvs:
        raise CannotBeJudgedError("The download names no TRV")
    if chosen is None and len(trvs) == 1:
        return next(iter(trvs))
    if chosen is not None and chosen in trvs:
        return chosen
    listed = ", ".join(
        f"{entity_id} ({_model_of(trv)})" for entity_id, trv in trvs.items()
    )
    problem = (
        "The room has several TRVs."
        if chosen is None
        else f"The room has no TRV {chosen}."
    )
    raise CannotBeJudgedError(f"{problem} Name one of them with --trv: {listed}")


def _read_integration(value: object, place: str) -> str:
    integration = _text(value, place)
    if integration not in _vocabulary("integrations"):
        raise CannotBeJudgedError(
            f"The device list knows no integration {integration}: add it to"
            f" {VOCABULARY.name} first"
        )
    return integration


def read_trv(document: object, chosen: str | None) -> RecordedTrv:
    """Return what a diagnostics download says about the tested TRV."""
    data = _object(_object(document, "the download").get("data"), "data")
    versions = _object(data.get("versions"), "data.versions")
    better_thermostat_version = _read_version(versions, "better_thermostat")
    home_assistant_version = _read_version(versions, "home_assistant")
    _refuse_old_version(better_thermostat_version)
    if "write_log" not in data:
        raise CannotBeJudgedError("The download has no write log")
    trvs = _object(data.get("thermostat"), "data.thermostat")
    entity_id = _choose_trv(trvs, chosen)
    logs = _object(data["write_log"], "data.write_log")
    if not logs.get(entity_id):
        raise CannotBeJudgedError(f"The download has no write log of {entity_id}")

    place = f"data.thermostat.{entity_id}"
    trv = _object(trvs[entity_id], place)
    integration = _read_integration(
        trv.get("bt_integration"), f"{place}.bt_integration"
    )
    calibration = _member(
        CalibrationOutput,
        _object(trv.get("bt_config"), f"{place}.bt_config").get("calibration"),
        f"{place}.bt_config.calibration",
    )
    device = trv.get("device")
    shown_firmware = device.get("sw_version") if isinstance(device, dict) else None

    place = "data.trv_status.trvs"
    statuses = _object(data.get("trv_status"), "data.trv_status").get("trvs")
    status = _member(
        TrvStatus,
        _object(_object(statuses, place).get(entity_id), f"{place}.{entity_id}").get(
            "status"
        ),
        f"{place}.{entity_id}.status",
    )

    place = f"data.write_log.{entity_id}"
    channels = {
        name: _object(log, f"{place}.{name}")
        for name, log in _object(logs[entity_id], place).items()
    }
    writes = [
        entry
        for name in REGULATING_CHANNELS[calibration]
        if name in channels
        for entry in _read_entries(
            channels[name].get("entries"), f"{place}.{name}.entries"
        )
        if _is_write(entry)
    ]
    if not writes:
        raise CannotBeJudgedError(
            f"The write log holds no write of the {CHANNEL_NAMES[calibration]}, which"
            f" regulates under {_vocabulary('calibration_types')[calibration]}"
        )
    days = {
        name: _read_days(log.get("days"), f"{place}.{name}.days")
        for name, log in channels.items()
    }
    if not any(days.get(name) for name in REGULATING_CHANNELS[calibration]):
        raise CannotBeJudgedError(
            f"{place} counts no day of the {CHANNEL_NAMES[calibration]}"
        )
    return RecordedTrv(
        entity_id=entity_id,
        model=_model_of(trv),
        integration=integration,
        shown_firmware=shown_firmware if isinstance(shown_firmware, str) else None,
        calibration=calibration,
        status=status,
        better_thermostat_version=better_thermostat_version,
        home_assistant_version=home_assistant_version,
        days=days,
        writes=sorted(writes, key=lambda write: write.first_at),
        room_distances=_read_room_distances(data.get("flight_recorder")),
    )


def _at_home(moment: datetime, writes: Sequence[LoggedEntry]) -> datetime:
    """Return a typed-in time in the time zone the home had around it.

    A time without an offset is a reading of the clock at home.
    """

    def distance(write: LoggedEntry) -> timedelta:
        if moment.tzinfo is None:
            return abs(write.first_at.replace(tzinfo=None) - moment)
        return abs(write.first_at - moment)

    home = min(writes, key=distance).first_at.tzinfo
    if moment.tzinfo is None:
        return moment.replace(tzinfo=home)
    return moment.astimezone(home)


def _values_held_at(moment: datetime, writes: Sequence[LoggedEntry]) -> set[float]:
    """Return each value the TRV can have held at ``moment``.

    That is the one sent last and the one confirmed last. A run that goes on
    past ``moment`` can have been sent until then, so more than one can be last.
    """
    surely_sent = max(
        write.last_at if write.last_at < moment else write.first_at for write in writes
    )
    held = {
        write.value for write in writes if min(write.last_at, moment) >= surely_sent
    }
    confirmed = [
        (write.confirmed_at, write.value) for write in writes if write.confirmed_at
    ]
    if confirmed:
        held.add(max(confirmed)[1])
    return held


def _recovery(
    trv: RecordedTrv, disconnection: Disconnection, first_day: date, last_day: date
) -> Recovery:
    """Return whether a confirmed write follows the end of the disconnection."""
    channel = CHANNEL_NAMES[trv.calibration]
    start, end = disconnection.start, disconnection.end
    if end - start < MIN_DISCONNECTION:
        minutes = MIN_DISCONNECTION // timedelta(minutes=1)
        return Recovery(None, f"the disconnection lasted less than {minutes} minutes")
    if start.date() < first_day or end.date() > last_day:
        return Recovery(
            None,
            "the disconnection lies outside the recorded days,"
            f" {first_day} to {last_day}",
        )
    since = [write for write in trv.writes if write.last_at > end]
    if any(write.answered_after(end) for write in since):
        return Recovery(True)
    if not since:
        return Recovery(None, f"no write of the {channel} follows the disconnection")
    before = [write for write in trv.writes if write.first_at < start]
    if not before:
        return Recovery(
            None, "the write log no longer holds a write from before the disconnection"
        )
    held = _values_held_at(start, before)
    if any(write.confirmed_at is None and write.value not in held for write in since):
        return Recovery(False)
    return Recovery(
        None,
        f"since the disconnection the TRV was only sent the {channel} it already held,"
        " and a TRV can leave that unanswered",
    )


def measure(trv: RecordedTrv, disconnection: Disconnection) -> Measured:
    """Return the values of the device test.

    It starts with the first day of the regulating channel: what the other
    channels wrote before belongs to another calibration type. The tester has to
    take the TRV off the network, so a write nobody could answer in that time
    does not count against it. The daily counts name no hour, so the failed
    writes leave out the whole day.
    """
    start, end = disconnection.start, disconnection.end
    first_day = min(trv.regulating_days)
    last_day = max(day for days in trv.days.values() for day in days)
    writes = [
        write for write in trv.writes if write.first_at < start or write.last_at > end
    ]
    counts = [
        count
        for days in trv.days.values()
        for day, count in days.items()
        if day >= first_day and not start.date() <= day <= end.date()
    ]
    if not writes or not any(count.writes for count in counts):
        raise CannotBeJudgedError(
            "Nothing is left to judge: every write lies in the disconnection"
        )
    return Measured(
        first_day=first_day,
        last_day=last_day,
        counted_writes=writes,
        confirmed_writes=Share(
            sum(write.confirmed_at is not None for write in writes), len(writes)
        ),
        failed_writes=Share(
            sum(count.failed for count in counts), sum(count.writes for count in counts)
        ),
        writes_per_day=max(trv.regulating_days.values()),
        recovery=_recovery(trv, disconnection, first_day, last_day),
        status=trv.status,
    )


def _held_against(
    name: str, value: str, limit: Limit, limit_text: str, keeps: Callable[[float], bool]
) -> Check:
    if isinstance(limit, NoLimit):
        return Check(
            name, value, limit.value, Verdict.CANNOT_BE_JUDGED, "no limit is set"
        )
    return Check(
        name,
        value,
        limit_text.format(limit),
        Verdict.PASSED if keeps(limit) else Verdict.FAILED,
    )


def _judge_length(measured: Measured) -> Check:
    long_enough = measured.recorded_days >= MIN_RECORDED_DAYS
    return Check(
        "Length",
        f"{measured.recorded_days} days",
        f"at least {MIN_RECORDED_DAYS} days",
        Verdict.PASSED if long_enough else Verdict.CANNOT_BE_JUDGED,
        None if long_enough else "the write log covers too few days",
    )


def _judge_confirmed_writes(measured: Measured, limit: Limit) -> Check:
    check = _held_against(
        "Confirmed writes",
        f"{measured.confirmed_writes.rounded_down:g} %",
        limit,
        "at least {:g} %",
        lambda limit: measured.confirmed_writes.percent >= limit,
    )
    if measured.confirmed_writes.part:
        return check
    return replace(
        check,
        verdict=Verdict.CANNOT_BE_JUDGED,
        reason="the TRV never confirmed a write, so nothing shows that it takes them",
    )


def _judge_recovery(recovery: Recovery) -> Check:
    if recovery.confirmed is None:
        return Check(
            "Recovery", "unknown", "yes", Verdict.CANNOT_BE_JUDGED, recovery.unknown
        )
    if recovery.confirmed:
        return Check("Recovery", "yes", "yes", Verdict.PASSED)
    return Check("Recovery", "no", "yes", Verdict.FAILED)


def judge(measured: Measured, limits: Limits) -> list[Check]:
    """Hold each value against its limit."""
    return [
        _judge_length(measured),
        _judge_confirmed_writes(measured, limits.min_confirmed_writes_percent),
        _held_against(
            "Failed writes",
            f"{measured.failed_writes.rounded_up:g} %",
            limits.max_failed_writes_percent,
            "at most {:g} %",
            lambda limit: measured.failed_writes.percent <= limit,
        ),
        _held_against(
            "Writes per day",
            f"{measured.writes_per_day}",
            limits.max_writes_per_day,
            "at most {:g}",
            lambda limit: measured.writes_per_day <= limit,
        ),
        _judge_recovery(measured.recovery),
        Check(
            "Status",
            measured.status.value,
            TrvStatus.OK.value,
            Verdict.PASSED if measured.status is TrvStatus.OK else Verdict.FAILED,
        ),
    ]


def overall(checks: Sequence[Check]) -> Verdict:
    """Return the result of the device test: the worst of its checks."""
    verdicts = {check.verdict for check in checks}
    for verdict in (Verdict.CANNOT_BE_JUDGED, Verdict.FAILED):
        if verdict in verdicts:
            return verdict
    return Verdict.PASSED


def _quoted(text: str) -> str:
    """Return a text as a double-quoted YAML scalar of printable ASCII."""
    escaped = text.encode("unicode_escape").decode("ascii").replace('"', '\\"')
    return f'"{escaped}"'


def record(trv: RecordedTrv, measured: Measured, tester: Tester) -> list[str]:
    """Return the test record, indented for ``tests`` of a device."""
    recovered = "true" if measured.recovery.confirmed else "false"
    lines = [
        f"- integration: {_quoted(trv.integration)}",
        f"  calibration_type: {_quoted(trv.calibration)}",
        f"  firmware: {_quoted(tester.firmware)}",
        f"  date: {_quoted(measured.last_day.isoformat())}",
        f"  better_thermostat_version: {_quoted(trv.better_thermostat_version)}",
        f"  home_assistant_version: {_quoted(trv.home_assistant_version)}",
        "  measured:",
        f"    recorded_days: {measured.recorded_days}",
        f"    confirmed_writes_percent: {measured.confirmed_writes.rounded_down:g}",
        f"    failed_writes_percent: {measured.failed_writes.rounded_up:g}",
        f"    writes_per_day: {measured.writes_per_day}",
        f"    confirmed_after_disconnection: {recovered}",
        f"    trv_status: {_quoted(measured.status)}",
        f"  issue: {_quoted(tester.issue)}",
    ]
    return [f"      {line}" for line in lines]


def _record_with_its_place(
    trv: RecordedTrv, measured: Measured, tester: Tester
) -> list[str]:
    lines = [
        "",
        "Add this record to `tests` of the device in website/src/data/devices.yaml.",
    ]
    if tester.issue == ISSUE_PLACEHOLDER:
        lines.append(
            "Put the link to the issue with the download in place of the placeholder:"
            " the website does not build with it."
        )
    return [*lines, "", *record(trv, measured, tester)]


def _table(checks: Sequence[Check]) -> list[str]:
    rows = [("Check", "Value", "Limit", "Result")] + [
        (check.name, check.value, check.limit, check.verdict.value) for check in checks
    ]
    widths = [max(len(cell) for cell in column) for column in zip(*rows, strict=True)]
    return [
        "  ".join(
            cell.ljust(width) for cell, width in zip(row, widths, strict=True)
        ).rstrip()
        for row in rows
    ]


def _is_version_of_zigbee2mqtt(firmware: str) -> bool:
    """Return whether Home Assistant shows the bridge's version as the firmware."""
    return firmware.casefold().startswith("zigbee2mqtt")


def _firmware_line(typed_in: str, shown: str | None) -> str:
    line = f"Firmware: {typed_in}, as typed in"
    if not shown or shown == typed_in:
        return line
    if _is_version_of_zigbee2mqtt(shown):
        return (
            f"{line}. The download shows the version of Zigbee2MQTT in its place:"
            f" {shown}"
        )
    return f"{line}. The download shows another one: {shown}"


def _plain(line: str) -> str:
    """Return a line a terminal shows as it is: short, and printable ASCII only.

    Whatever else the download put into it is written as an escape.
    """
    if len(line) > MAX_LINE_LENGTH:
        line = f"{line[:MAX_LINE_LENGTH]}..."
    return re.sub(
        "[^ -~]", lambda found: found[0].encode("unicode_escape").decode(), line
    )


def _notes(
    trv: RecordedTrv, measured: Measured, disconnection: Disconnection
) -> list[str]:
    """Return what the values do and do not tell."""
    writes = measured.counted_writes
    replaced = sum(
        write.confirmed_at is None and later.first_at - write.last_at < TIME_TO_REPORT
        for write, later in pairwise(writes)
    )
    unconfirmed = sum(write.confirmed_at is None for write in writes)
    lines = [
        f"Confirmed writes is the share of the {len(writes)} entries the write log"
        " still holds."
        f" They stand for {sum(write.count for write in writes)} writes."
        f" The oldest is from {writes[0].first_at}.",
        f"Unconfirmed entries: {unconfirmed}. Replaced within"
        f" {TIME_TO_REPORT // timedelta(minutes=1)} minutes, before the TRV could"
        f" report: {replaced}.",
    ]
    if trv.calibration in TOLERANCES:
        lines.append(TOLERANCES[trv.calibration])
    lines.append(
        f"Failed writes is the share of all {measured.failed_writes.whole} writes on"
        " every channel of the TRV in the recorded days, without the day of the"
        " disconnection."
    )
    if left_out := len(trv.writes) - len(writes):
        lines.append(
            f"Left out: {left_out} entries sent during the disconnection, which the TRV"
            " could not answer."
        )
    if any(
        confirmed_at and disconnection.start < confirmed_at < disconnection.end
        for write in trv.writes
        for confirmed_at in (write.first_confirmed_at, write.confirmed_at)
    ):
        lines.append(
            "The TRV confirmed a write during the noted disconnection. Check its times"
            " before you use the result."
        )
    return lines


def _room_line(distances: Sequence[float]) -> str:
    if not distances:
        return "Room: the distance from its target is not known"
    return (
        f"Room: {round(sum(distances) / len(distances), 2):g} K from its target on"
        f" average of the last {len(distances)} control decisions"
        " (information, no check)"
    )


def report(
    download: Path, chosen: str | None, tester: Tester, limits: Limits
) -> tuple[Verdict, list[str]]:
    """Return the result of a download and the lines that explain it."""
    if _is_version_of_zigbee2mqtt(tester.firmware):
        raise CannotBeJudgedError(
            f"{tester.firmware} is the version of Zigbee2MQTT and not the firmware of"
            " the TRV, which stands on its device page in Zigbee2MQTT"
        )
    trv = read_trv(_parse(_read_file(download)), chosen)
    disconnection = Disconnection(
        _at_home(tester.disconnection.start, trv.writes),
        _at_home(tester.disconnection.end, trv.writes),
    )
    measured = measure(trv, disconnection)
    checks = judge(measured, limits)
    verdict = overall(checks)
    channel = CHANNEL_NAMES[trv.calibration]
    lines = [
        f"TRV: {trv.entity_id}, model {trv.model} under"
        f" {_vocabulary('integrations')[trv.integration]}",
        _firmware_line(tester.firmware, trv.shown_firmware),
        f"Calibration type: {_vocabulary('calibration_types')[trv.calibration]},"
        f" which regulates through the {channel}",
        f"Recorded: {measured.first_day} to {measured.last_day}, with writes of the"
        f" {channel} on {len(trv.regulating_days)} days",
        f"Disconnected: {disconnection.start} to {disconnection.end}",
        "",
        *_table(checks),
        "",
        *_notes(trv, measured, disconnection),
        _room_line(trv.room_distances),
        "",
        f"Result: {verdict.value}",
        *(
            f"- {check.name}: {check.reason}"
            for check in checks
            if check.reason is not None
        ),
    ]
    if verdict is Verdict.PASSED:
        lines += _record_with_its_place(trv, measured, tester)
    return verdict, lines


def _firmware(text: str) -> str:
    firmware = text.strip()
    if not 0 < len(firmware) <= MAX_FIRMWARE_LENGTH or not firmware.isprintable():
        raise argparse.ArgumentTypeError(
            f"write the firmware in 1 to {MAX_FIRMWARE_LENGTH} visible characters"
        )
    return firmware


def _typed_moment(text: str) -> datetime:
    """Return a day with a time. A day alone would silently mean midnight."""
    try:
        moment = datetime.fromisoformat(text.strip())
    except ValueError:
        moment = None
    if moment is None or ":" not in text or not _can_be_logged(moment.date()):
        raise argparse.ArgumentTypeError(
            f"write a day since {FIRST_DAY_WITH_A_LOG} and a time, such as"
            " '2027-01-05 14:00'"
        )
    return moment


def _issue(text: str) -> str:
    if ISSUE_LINK.fullmatch(text) is None:
        raise argparse.ArgumentTypeError(
            "write the link of an issue of this repository, such as"
            " https://github.com/KartoffelToby/better_thermostat/issues/1234"
        )
    return text


def parser() -> argparse.ArgumentParser:
    """Return the arguments of the command."""
    arguments = argparse.ArgumentParser(
        prog="judge_device_test",
        description=(
            "Judge a device test from the diagnostics download of its room. The exit"
            " code is 0 for passed, 1 for failed, 3 for cannot be judged and 2 for a"
            " wrong argument."
        ),
    )
    arguments.add_argument(
        "download", type=Path, help="the diagnostics download of Better Thermostat"
    )
    arguments.add_argument(
        "--trv", help="entity ID of the tested TRV, needed in a room with several"
    )
    arguments.add_argument(
        "--firmware",
        required=True,
        type=_firmware,
        help="firmware of the TRV as the tester read it",
    )
    when = (
        "as day and time: without an offset it is the clock at the tester's home,"
        " with one such as +01:00 or Z it is that moment"
    )
    arguments.add_argument(
        "--disconnected-from",
        required=True,
        type=_typed_moment,
        help=f"start of the disconnection, {when}",
    )
    arguments.add_argument(
        "--disconnected-until",
        required=True,
        type=_typed_moment,
        help=f"end of the disconnection, {when}",
    )
    arguments.add_argument(
        "--issue",
        type=_issue,
        help="link to the issue that holds the download; without it the record gets a"
        " placeholder",
    )
    return arguments


def main(argv: Sequence[str] | None = None, limits: Limits = LIMITS) -> int:
    """Run the command and return its exit code."""
    arguments = parser().parse_args(argv)
    tester = Tester(
        firmware=arguments.firmware,
        disconnection=Disconnection(
            arguments.disconnected_from, arguments.disconnected_until
        ),
        issue=arguments.issue or ISSUE_PLACEHOLDER,
    )
    try:
        verdict, lines = report(arguments.download, arguments.trv, tester, limits)
    except CannotBeJudgedError as error:
        verdict = Verdict.CANNOT_BE_JUDGED
        lines = [f"Result: {verdict.value}", f"- {error}"]
    print("\n".join(_plain(line) for line in lines))
    return EXIT_CODES[verdict]


if __name__ == "__main__":
    sys.exit(main())
