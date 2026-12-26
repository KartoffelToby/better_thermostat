"""The sensor, the change sensors and the logbook name what the presence did.

They say when, as for any other change. The names of the persons stay out of
the diagnostics download.
"""

from collections.abc import Mapping

from homeassistant.helpers.json import json_dumps
from homeassistant.helpers.translation import async_get_translations
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_capture_events

from custom_components.better_thermostat.diagnostics import (
    async_get_config_entry_diagnostics,
)
from custom_components.better_thermostat.logbook import (
    mode_change_message,
    target_change_message,
)
from custom_components.better_thermostat.utils.const import (
    EVENT_MODE_CHANGED,
    EVENT_TARGET_CHANGED,
)

from .presence_room import ANNA, BEN, MOTION, presence_room


def _part[T](download: Mapping[str, object], key: str, kind: type[T]) -> T:
    part = download[key]
    assert isinstance(part, kind)
    return part


def _shown_change(hass, room, sensor):
    state = hass.states.get(room.entity("sensor", sensor))
    return state.state, state.attributes["actor"]


async def test_both_change_sensors_name_the_absence_and_the_return(hass):
    room = await presence_room(hass)
    await room.select("comfort")

    await room.leave()
    for sensor in ("target_change", "mode_change"):
        assert _shown_change(hass, room, sensor) == ("absence", "better_thermostat")

    await room.come_home()
    for sensor in ("target_change", "mode_change"):
        assert _shown_change(hass, room, sensor) == ("return", "better_thermostat")


async def test_the_presence_sensor_offers_its_three_phases(hass):
    room = await presence_room(hass, persons=(), sensors=(MOTION,))

    presence = hass.states.get(room.entity("sensor", "presence"))

    assert presence.state == "present"
    assert presence.attributes["options"] == ["present", "away", "preheating"]


@pytest.mark.parametrize(
    ("language", "absence", "back"),
    [
        ("en", "Nobody there, Better Thermostat", "Return, Better Thermostat"),
        ("de", "Niemand da, Better Thermostat", "Rückkehr, Better Thermostat"),
    ],
)
async def test_the_logbook_names_the_cause(hass, language, absence, back):
    room = await presence_room(hass)
    await room.select("comfort")
    targets = async_capture_events(hass, EVENT_TARGET_CHANGED)
    modes = async_capture_events(hass, EVENT_MODE_CHANGED)

    await room.leave()
    await room.come_home()

    translations = await async_get_translations(
        hass, language, "entity", ["better_thermostat"]
    )
    for messages in (
        [target_change_message(event.data, translations, "°C") for event in targets],
        [mode_change_message(event.data, translations) for event in modes],
    ):
        assert [message.split("(")[1] for message in messages] == [
            f"{absence})",
            f"{back})",
        ]


async def test_every_change_says_when_it_was_made(hass):
    """An absence is dated like any other cause: a diagnosis needs the time."""
    room = await presence_room(hass)
    await room.select("comfort")
    changes = async_capture_events(hass, EVENT_MODE_CHANGED)

    await room.leave()
    shown = [hass.states.get(room.entity("sensor", "mode_change")).attributes]
    await room.come_home()
    shown.append(hass.states.get(room.entity("sensor", "mode_change")).attributes)
    download = await async_get_config_entry_diagnostics(hass, room.entry)

    assert [event.data["cause"] for event in changes] == ["absence", "return"]
    dated = [event.data["changed_at"] for event in changes]
    assert all(dt_util.parse_datetime(moment) for moment in dated)
    assert [attributes["changed_at"] for attributes in shown] == dated
    assert [change["changed_at"] for change in _part(download, "mode_changes", list)][
        -2:
    ] == dated


async def test_the_download_names_no_person(hass):
    room = await presence_room(hass, persons=(ANNA, BEN), sensors=(MOTION,))
    await room.leave(ANNA, minutes=1)

    download = await async_get_config_entry_diagnostics(hass, room.entry)

    settings = _part(download, "info", dict)
    assert settings["persons"] == "**REDACTED**"
    assert settings["presence_sensors"] == [MOTION]
    text = json_dumps(download)
    assert ANNA not in text
    assert BEN not in text
