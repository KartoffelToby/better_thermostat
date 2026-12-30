"""Made-up diagnostics downloads of a device test, and a way to judge them.

The sound download records eight days. The regulating channel writes 80 times,
twelve times on its busiest day, and the log still holds 16 of these writes, of
which the TRV confirmed 15. One of the 82 writes on all channels failed. The TRV
was off the network from 14:00 to 14:30 on 9 December.
"""

from collections.abc import Mapping, Sequence
from contextlib import redirect_stdout
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from io import StringIO
import json
from pathlib import Path
from typing import Any

import yaml

from scripts.judge_device_test import Limits, NoLimit, main

TRV = "climate.study_trv"
HOME_ZONE = timezone(timedelta(hours=1))
FIRST_WRITE = datetime(2026, 12, 5, 6, 0, tzinfo=HOME_ZONE)
WRITES_PER_DAY = [10, 12, 10, 10, 10, 10, 10, 8]
ISSUE = "https://github.com/KartoffelToby/better_thermostat/issues/1234"
TYPED_IN = {
    "--firmware": "22190930",
    "--disconnected-from": "2026-12-09 14:00",
    "--disconnected-until": "2026-12-09 14:30",
    "--issue": ISSUE,
}
LIMITS = Limits(
    min_confirmed_writes_percent=90, max_failed_writes_percent=5, max_writes_per_day=40
)
NO_LIMITS = Limits(
    min_confirmed_writes_percent=NoLimit.NOT_SET,
    max_failed_writes_percent=NoLimit.NOT_SET,
    max_writes_per_day=NoLimit.NOT_SET,
)
RECORD_MARK = "      - integration:"

type Download = dict[str, Any]


def at(day: int, hour: int, minute: int = 0) -> str:
    """Return a time of December 2026 the way the download writes it."""
    return datetime(2026, 12, day, hour, minute, tzinfo=HOME_ZONE).isoformat()


def write(
    value: float, first_at: str, confirmed_at: str | None = None, **more: object
) -> Download:
    """Return one entry of the write log."""
    entry: Download = {
        "event": "sent",
        "value": value,
        "first_at": first_at,
        "attempts": 1,
        **more,
    }
    if confirmed_at is not None:
        entry["confirmed_at"] = confirmed_at
    return entry


def sound_writes() -> list[Download]:
    """Return two writes a day, each confirmed a minute later but the second."""
    writes: list[Download] = []
    for index in range(16):
        moment = FIRST_WRITE + index * timedelta(hours=12)
        confirmed = (moment + timedelta(minutes=1)).isoformat()
        writes.append(
            write(18 + index % 7, moment.isoformat(), None if index == 1 else confirmed)
        )
    return writes


def days(writes: Sequence[int], *, failed_on_second: int = 0) -> Download:
    """Return the daily counts of a channel from 5 December on."""
    return {
        f"2026-12-{5 + index:02}": {
            "writes": count,
            "attempts": count,
            "failed": failed_on_second if index == 1 else 0,
        }
        for index, count in enumerate(writes)
    }


def trv_facts(calibration: str = "target_temp_based") -> Download:
    """Return what the download says about one TRV."""
    return {
        "name": "Study",
        "state": "heat",
        "attributes": {"current_temperature": 20.5},
        "bt_config": {"calibration": calibration, "calibration_mode": "default"},
        "bt_adapter": "mqtt",
        "bt_integration": "mqtt",
        "model": "SPZB0001",
        "device": {"integration": "mqtt", "sw_version": "22190930"},
    }


def sound_download(
    calibration: str = "target_temp_based", channel: str = "temperature"
) -> Download:
    """Return the download of a TRV that passes its device test."""
    return {
        "home_assistant": {"version": "2026.12.3"},
        "custom_components": {},
        "integration_manifest": {"domain": "better_thermostat"},
        "setup_times": {},
        "data": {
            "versions": {
                "better_thermostat": "2.1.0-dev",
                "home_assistant": "2026.12.3",
            },
            "info": {"name": "Study"},
            "thermostat": {TRV: trv_facts(calibration)},
            "trv_status": {"room": "ok", "trvs": {TRV: {"status": "ok"}}},
            "flight_recorder": [
                {
                    "snapshot": {
                        "hvac_mode": "heat",
                        "heat_target_temperature": 21.0,
                        "room_temperature": room,
                    }
                }
                for room in (20.5, 21.25)
            ],
            "write_log": {
                TRV: {
                    channel: {
                        "days": days(WRITES_PER_DAY, failed_on_second=1),
                        "entries": sound_writes(),
                    },
                    "hvac_mode": {
                        "days": days([2]),
                        "entries": [write(1, at(5, 6)) | {"value": "heat"}],
                    },
                }
            },
        },
    }


def channel_log(download: Download, channel: str = "temperature") -> Download:
    """Return the log of one channel, to change it."""
    log: Download = download["data"]["write_log"][TRV][channel]
    return log


@dataclass(frozen=True)
class Judged:
    """What the maintainer gets from one run of the script."""

    exit_code: int
    output: str

    def row(self, check: str) -> str:
        """Return the line of one check with single spaces."""
        (line,) = [
            line for line in self.output.splitlines() if line.startswith(f"{check}  ")
        ]
        return " ".join(line.split())

    def printed_record(self) -> str:
        """Return the record exactly as it is printed."""
        return self.output[self.output.index(RECORD_MARK) :]

    def record(self) -> object:
        """Return the record as a YAML parser reads it."""
        (record,) = yaml.safe_load(self.printed_record())
        return record


def command(path: Path, typed_in: Mapping[str, str | None] | None = None) -> list[str]:
    """Return the arguments of the script; None leaves one of the usual out."""
    arguments = [str(path)]
    for name, value in {**TYPED_IN, **(typed_in or {})}.items():
        if value is not None:
            arguments += [name, value]
    return arguments


def judge(
    path: Path,
    download: object,
    typed_in: Mapping[str, str | None] | None = None,
    *,
    limits: Limits = LIMITS,
) -> Judged:
    """Write a download into a folder and run the script on it."""
    file = path / "download.json"
    file.write_text(json.dumps(download), encoding="utf-8")
    return judge_file(file, typed_in, limits=limits)


def judge_file(
    file: Path,
    typed_in: Mapping[str, str | None] | None = None,
    *,
    limits: Limits = LIMITS,
) -> Judged:
    """Run the script on a file."""
    output = StringIO()
    with redirect_stdout(output):
        exit_code = main(command(file, typed_in), limits)
    return Judged(exit_code, output.getvalue())
