"""A source that gets a new entity id stays a source, and stays unnamed.

The settings follow the rename. The names of persons and trackers are
private, so the log names neither the old id nor the new one above debug.
"""

import logging

from homeassistant.helpers import entity_registry as er
import pytest

from .conftest import wait_for_startup
from .presence_room import presence_room


@pytest.mark.parametrize(
    ("field", "platform"), [("persons", "device_tracker"), ("sensors", "binary_sensor")]
)
async def test_the_settings_follow_a_renamed_source(hass, caplog, field, platform):
    registry = er.async_get(hass)
    source = registry.async_get_or_create(platform, "test", "source-1").entity_id
    renamed = f"{platform}.carla_phone"
    room = await presence_room(hass, **{"persons": (), field: (source,)})
    stored = "persons" if field == "persons" else "presence_sensors"

    with caplog.at_level(logging.INFO, logger="custom_components.better_thermostat"):
        caplog.clear()
        registry.async_update_entity(source, new_entity_id=renamed)
        await hass.async_block_till_done()
        await wait_for_startup(hass, room.entry)
        logged = [
            record.getMessage()
            for record in caplog.records
            if record.name.startswith("custom_components.better_thermostat")
            and (source in record.getMessage() or renamed in record.getMessage())
        ]

    assert room.entry.options[stored] == [renamed]
    assert bool(logged) == (field == "sensors")
