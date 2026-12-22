"""The diagnostics download shows what went out to a TRV, also after a restart."""

from typing import cast
from unittest.mock import patch

from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.better_thermostat.events.temperature import (
    _commit_temperature_update,
)
from custom_components.better_thermostat.model_fixes.types import ModelQuirks

from .conftest import (
    BT_ENTITY,
    WRITE_BUDGET,
    make_entry,
    profile_id,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV, ZHA_VALVE_QUIRK_TRV

_CONTROLLING = "custom_components.better_thermostat.utils.controlling"


async def _write_log(
    hass, entry, entity_id
) -> dict[str, dict[str, list[dict[str, object]]]]:
    download = await async_get_config_entry_diagnostics(hass, entry)
    logs = cast(
        "dict[str, dict[str, dict[str, list[dict[str, object]]]]]",
        download["write_log"],
    )
    return logs[entity_id]


async def _written_setpoints(hass, entry, entity_id) -> list[dict[str, object]]:
    log = await _write_log(hass, entry, entity_id)
    entries = log.get("temperature", {"entries": []})["entries"]
    return [logged for logged in entries if logged["event"] == "sent"]


@pytest.mark.parametrize(
    "fake_trv", [GENERIC_HEAT_TRV, ZHA_VALVE_QUIRK_TRV], indirect=True, ids=profile_id
)
async def test_a_confirmed_setpoint_is_in_the_download_after_a_reload(hass, fake_trv):
    """The evidence of a problem outlives the restart that is tried first."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    fake_trv.set_temperature_calls.clear()
    # Startup has just written to the TRV; without the budget the target would
    # wait out the minimum interval between two writes.
    with patch(WRITE_BUDGET, 0.0):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "temperature": 23.5},
            blocking=True,
        )
        assert await wait_for(hass, lambda: fake_trv.set_temperature_calls)
    await hass.async_block_till_done()

    before = await _written_setpoints(hass, entry, fake_trv.entity_id)
    assert before[-1]["value"] == fake_trv.set_temperature_calls[-1]
    assert "confirmed_at" in before[-1]

    assert await hass.config_entries.async_reload(entry.entry_id)
    await wait_for_startup(hass, entry)
    after = await _written_setpoints(hass, entry, fake_trv.entity_id)
    assert after[: len(before)] == before


@pytest.mark.parametrize(
    "fake_trv", [ZHA_VALVE_QUIRK_TRV], indirect=True, ids=profile_id
)
async def test_the_log_follows_a_trv_renamed_while_running(hass, fake_trv):
    """A new entity id does not cost the TRV its history."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    await hass.async_block_till_done()
    before = await _write_log(hass, entry, fake_trv.entity_id)
    assert before

    er.async_get(hass).async_update_entity(
        fake_trv.entity_id, new_entity_id="climate.renamed_trv"
    )
    await hass.async_block_till_done()
    await wait_for_startup(hass, entry)

    after = await _write_log(hass, entry, "climate.renamed_trv")
    for channel, log in before.items():
        assert after[channel]["entries"][0]["first_at"] == log["entries"][0]["first_at"]


async def test_a_setpoint_the_quirk_wrote_is_in_the_log(hass, fake_trv):
    """A model that is written its own way leaves the same evidence."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    with (
        patch(WRITE_BUDGET, 0.0),
        patch(
            f"{_CONTROLLING}.override_set_temperature", autospec=True, return_value=True
        ) as quirk,
    ):
        await hass.services.async_call(
            "climate",
            "set_temperature",
            {"entity_id": BT_ENTITY, "temperature": 23.5},
            blocking=True,
        )
        assert await wait_for(hass, lambda: quirk.await_count)
        await hass.async_block_till_done()

    written = await _written_setpoints(hass, entry, fake_trv.entity_id)
    assert written[-1]["value"] == quirk.await_args_list[-1].args[2]


class _MirroringQuirks:
    """The TRV's own quirks, plus an input for the room temperature."""

    def __init__(self, quirks) -> None:
        self._quirks = quirks
        self.mirrored: list[float] = []

    def __getattr__(self, name):
        return getattr(self._quirks, name)

    async def maybe_set_external_temperature(self, _host, _entity_id, temperature):
        self.mirrored.append(temperature)
        return True


async def test_the_mirrored_room_temperature_is_in_the_log(hass, fake_trv):
    """Both the sensor's change and the periodic re-send count as writes."""
    set_room_sensor(hass, 18.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    bt = await wait_for_startup(hass, entry)
    trv = bt.real_trvs[fake_trv.entity_id]
    quirks = _MirroringQuirks(trv.model_quirks)
    trv.model_quirks = cast("ModelQuirks", quirks)

    await _commit_temperature_update(bt, 19.0)
    await bt._external_temperature_keepalive()

    log = await _write_log(hass, entry, fake_trv.entity_id)
    entries = log["external_temperature"]["entries"]
    assert len(quirks.mirrored) == 2
    assert sum(cast("int", logged.get("count", 1)) for logged in entries) == 2
    assert entries[0]["value"] == quirks.mirrored[0]
