"""The device test script judges a diagnostics download against fixed limits.

The maintainer hands it the download and what the tester typed into the issue
form. It answers with each measured value beside its limit, with the result, and
on a pass with the record for the device list.
"""

from tests.device_test_download import ISSUE, judge, sound_download


def test_a_sound_download_passes_and_prints_its_record(tmp_path):
    judged = judge(tmp_path, sound_download())

    assert judged.exit_code == 0
    assert "Result: passed" in judged.output.splitlines()
    assert judged.record() == {
        "integration": "mqtt",
        "calibration_type": "target_temp_based",
        "firmware": "22190930",
        "date": "2026-12-12",
        "better_thermostat_version": "2.1.0-dev",
        "home_assistant_version": "2026.12.3",
        "measured": {
            "recorded_days": 8,
            "confirmed_writes_percent": 93.7,
            "failed_writes_percent": 1.4,
            "writes_per_day": 12,
            "confirmed_after_disconnection": True,
            "trv_status": "ok",
        },
        "issue": ISSUE,
    }


def test_every_check_stands_beside_its_value_and_its_limit(tmp_path):
    judged = judge(tmp_path, sound_download())

    assert [
        judged.row(check)
        for check in (
            "Length",
            "Confirmed writes",
            "Failed writes",
            "Writes per day",
            "Recovery",
            "Status",
        )
    ] == [
        "Length 8 days at least 7 days passed",
        "Confirmed writes 93.7 % at least 90 % passed",
        "Failed writes 1.4 % at most 5 % passed",
        "Writes per day 12 at most 40 passed",
        "Recovery yes yes passed",
        "Status ok ok passed",
    ]
