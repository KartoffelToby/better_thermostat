"""A TRV that shows its offset on its climate entity can answer with no change.

Tado and deCONZ have no offset entity. A TRV that is sent the offset it already
holds reports the same state with the same attributes, which Home Assistant hands
on as a report and not as a change.
"""

from dataclasses import replace
from datetime import datetime
from typing import Any, cast

from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_mock_service

from custom_components.better_thermostat.adapters.delegate import set_calibration_offset
from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from tests.factories import release_device

from .conftest import (
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
    writes_confirmed,
)
from .device_profiles import TADO_OFFSET_TRV

DECONZ_OFFSET_TRV = replace(
    TADO_OFFSET_TRV, name="deconz_offset_trv", integration="deconz"
)
BOTH = pytest.mark.parametrize(
    ("fake_trv", "service", "shown"),
    [
        pytest.param(
            TADO_OFFSET_TRV,
            ("tado", "set_climate_temperature_offset"),
            {"offset_celsius": 2.5},
            id="tado",
        ),
        pytest.param(
            DECONZ_OFFSET_TRV, ("deconz", "configure"), {"offset": 250}, id="deconz"
        ),
    ],
    indirect=["fake_trv"],
)


async def _offset_entry(hass, entry, entity_id) -> dict[str, object]:
    """Return the newest offset entry as the download shows it."""
    download = await async_get_config_entry_diagnostics(hass, entry)
    logs = cast(
        "dict[str, dict[str, dict[str, list[dict[str, object]]]]]",
        download["write_log"],
    )
    return logs[entity_id]["offset"]["entries"][-1]


async def _sent_the_offset_it_holds(hass, trv, service, shown):
    """Let the TRV confirm an offset, and send it the same one again."""
    async_mock_service(hass, *service)
    set_room_sensor(hass, 18.0)
    entry = make_entry(trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    assert await writes_confirmed(hass, bt)
    assert await set_calibration_offset(bt, trv.entity_id, 2.5)
    trv._attr_extra_state_attributes = shown
    trv.async_write_ha_state()
    assert "confirmed_at" in await _offset_entry(hass, entry, trv.entity_id)
    assert await set_calibration_offset(bt, trv.entity_id, 2.5)
    return entry, bt


@BOTH
async def test_an_unchanged_report_confirms_the_repeated_offset(
    hass, fake_trv, service, shown
):
    entry, _bt = await _sent_the_offset_it_holds(hass, fake_trv, service, shown)
    changed_at = hass.states.get(fake_trv.entity_id).last_updated

    before = dt_util.now()
    fake_trv.async_write_ha_state()
    after = dt_util.now()

    assert hass.states.get(fake_trv.entity_id).last_updated == changed_at
    logged = await _offset_entry(hass, entry, fake_trv.entity_id)
    assert logged["value"] == 2.5
    confirmed_again = cast("str | None", logged.get("last_confirmed_at"))
    assert confirmed_again is not None
    assert before <= datetime.fromisoformat(confirmed_again) <= after


@BOTH
async def test_an_unchanged_report_of_a_released_trv_confirms_nothing(
    hass, fake_trv, service, shown
):
    entry, bt = await _sent_the_offset_it_holds(hass, fake_trv, service, shown)
    release_device(bt, fake_trv.entity_id, "trv")

    fake_trv.async_write_ha_state()

    logged = await _offset_entry(hass, entry, fake_trv.entity_id)
    assert "last_confirmed_at" not in logged


@BOTH
async def test_an_unloaded_thermostat_hears_no_unchanged_report(
    hass, fake_trv, service, shown
):
    entry, bt = await _sent_the_offset_it_holds(hass, fake_trv, service, shown)
    assert await hass.config_entries.async_unload(entry.entry_id)
    await hass.async_block_till_done()

    fake_trv.async_write_ha_state()

    log: Any = bt.real_trvs[fake_trv.entity_id].write_log.export()
    assert "last_confirmed_at" not in log["offset"]["entries"][-1]
