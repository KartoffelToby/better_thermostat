"""The device test script judges what the integration really exports.

The download is taken where a tester takes it, from the diagnostics view of Home
Assistant, and handed to the script unchanged. The write log is one the
integration has kept across a restart, so a key that is renamed in the
integration alone turns these tests red.
"""

from datetime import datetime, timedelta

from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
import yaml

from custom_components.better_thermostat.core.write_log import (
    LoggedChannel,
    TrvWriteLog,
    WriteEvent,
)
from custom_components.better_thermostat.utils.const import DOMAIN, VERSION
from scripts.judge_device_test import Limits, main

from .conftest import (
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import MQTT_OFFSET_TRV, VALVE_TRV, ZWAVE_CAPPED_TRV

LIMITS = Limits(
    min_confirmed_writes_percent=70, max_failed_writes_percent=5, max_writes_per_day=100
)


def week_of_writes(channel: LoggedChannel, today: datetime) -> TrvWriteLog:
    """Return the log of two confirmed writes on each of the last seven days."""
    log = TrvWriteLog()
    for days_ago in range(7, 0, -1):
        for hour in (6, 18):
            at = today.replace(hour=hour) - timedelta(days=days_ago)
            entry = log.begin(channel, days_ago + hour, at)
            entry.attempts = 1
            log.confirm(channel, at + timedelta(seconds=5))
            log.finish(channel, entry, WriteEvent.SENT)
    return log


@pytest.mark.parametrize(
    ("fake_trv", "channel", "calibration"),
    [
        pytest.param(
            ZWAVE_CAPPED_TRV, "temperature", "target_temp_based", id="setpoint"
        ),
        pytest.param(MQTT_OFFSET_TRV, "offset", "local_calibration_based", id="offset"),
        pytest.param(VALVE_TRV, "valve adapter", "direct_valve_based", id="valve"),
    ],
    indirect=["fake_trv"],
)
async def test_a_real_download_is_judged_as_it_is(
    hass, hass_client, hass_storage, tmp_path, capsys, fake_trv, channel, calibration
):
    today = dt_util.now().replace(minute=0, second=0, microsecond=0)
    entry = make_entry(fake_trv.profile)
    stored = week_of_writes(channel, today).export(for_restart=True)
    key = f"{DOMAIN}_write_log_{entry.entry_id}"
    hass_storage[key] = {"version": 1, "key": key, "data": {fake_trv.entity_id: stored}}
    set_room_sensor(hass, 18.0)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)

    assert await async_setup_component(hass, "diagnostics", {})
    client = await hass_client()
    response = await client.get(f"/api/diagnostics/config_entry/{entry.entry_id}")
    assert response.status == 200
    download = tmp_path / "download.json"
    download.write_bytes(await response.read())

    away = (today - timedelta(days=3)).replace(tzinfo=None)
    exit_code = main(
        [
            str(download),
            "--firmware",
            "1.0",
            "--disconnected-from",
            str(away.replace(hour=14)),
            "--disconnected-until",
            str(away.replace(hour=15)),
        ],
        LIMITS,
    )

    output = capsys.readouterr().out
    assert exit_code == 0, output
    (record,) = yaml.safe_load(output[output.index("      - integration:") :])
    assert record["integration"] == fake_trv.profile.integration
    assert record["calibration_type"] == calibration
    assert record["better_thermostat_version"] == VERSION
    assert record["measured"]["recorded_days"] >= 7
    assert record["measured"]["confirmed_after_disconnection"] is True
    assert record["measured"]["trv_status"] == "ok"
    assert "control decisions (information, no check)" in output
