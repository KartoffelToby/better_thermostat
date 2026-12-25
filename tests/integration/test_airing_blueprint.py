"""The airing message blueprint, run on thermostats that air a room.

Two thermostats share one window, so both rooms finish at the same moment.
The phones are notify entities that keep what they were sent.
"""

from dataclasses import replace
from datetime import datetime, timedelta
from typing import override

from freezegun import freeze_time
from homeassistant.components.notify import NotifyEntity, NotifyEntityFeature
from homeassistant.components.notify.const import DATA_COMPONENT
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.setup import async_setup_component
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from custom_components.better_thermostat.climate import BetterThermostat
from tests.unit.test_blueprints import BLUEPRINTS_DIR, _set_up_blueprint

from .conftest import (
    WINDOW_ID,
    build_devices,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV
from .test_airing import observations_taken

BLUEPRINT = BLUEPRINTS_DIR / "airing_finished_notify.yaml"
KITCHEN, BATH = "climate.kitchen_thermostat", "climate.bath_thermostat"
ALICE, BOB = "notify.alice", "notify.bob"
# Without an outdoor temperature an airing is over after this many minutes.
AIRING_MINUTES = 20


class _Phone(NotifyEntity):
    """A phone that keeps the title and the text of each message."""

    _attr_supported_features = NotifyEntityFeature.TITLE

    def __init__(self, name: str) -> None:
        """Name the phone."""
        self._attr_name = name
        self._attr_unique_id = name
        self.received: list[tuple[str | None, str]] = []

    @override
    async def async_send_message(self, message: str, title: str | None = None) -> None:
        """Keep the message."""
        self.received.append((title, message))


@pytest.fixture
async def phones(hass) -> list[_Phone]:
    """Return the phones of the household."""
    entities = [_Phone("Alice"), _Phone("Bob")]
    assert await async_setup_component(hass, "notify", {})
    await hass.data[DATA_COMPONENT].async_add_entities(entities)
    await hass.async_block_till_done()
    assert [phone.entity_id for phone in entities] == [ALICE, BOB]
    return entities


@pytest.fixture
async def rooms(hass) -> list[BetterThermostat]:
    """Start two thermostats, the first in the area Kitchen, the second in none."""
    trvs = [
        replace(GENERIC_HEAT_TRV, entity_id=f"climate.{room}", entity_name=room)
        for room in ("kitchen_trv", "bath_trv")
    ]
    await build_devices(hass, *trvs)
    set_room_sensor(hass, 19.0)
    hass.states.async_set(WINDOW_ID, "off")
    thermostats: list[BetterThermostat] = []
    for trv, name in zip(trvs, ("Kitchen thermostat", "Bath thermostat"), strict=True):
        entry = make_entry(trv, with_window=True, name=name)
        await setup_entry(hass, entry)
        thermostats.append(await wait_for_startup(hass, entry))
    await hass.async_block_till_done()
    registered = er.async_get(hass).async_get(KITCHEN)
    assert registered is not None
    assert registered.device_id is not None
    dr.async_get(hass).async_update_device(
        registered.device_id, area_id=ar.async_get(hass).async_create("Kitchen").id
    )
    return thermostats


async def _air(hass, rooms, start: datetime, minutes: int) -> None:
    """Open the window and let the minutes pass."""
    with freeze_time(start) as frozen:
        hass.states.async_set(WINDOW_ID, "on")
        await observations_taken(hass, *rooms)
        for _ in range(minutes):
            frozen.tick(timedelta(minutes=1))
            async_fire_time_changed(hass, dt_util.utcnow() + timedelta(seconds=1))
            await observations_taken(hass, *rooms)


async def _close(hass) -> None:
    hass.states.async_set(WINDOW_ID, "off")
    assert await wait_for(
        hass, lambda: hass.states.get(KITCHEN).attributes["airing"] == "closed"
    )


async def test_each_room_sends_one_message_to_each_phone(hass, rooms, phones):
    """Two rooms that finish together tell both phones about both."""
    await _set_up_blueprint(
        hass,
        BLUEPRINT,
        {"thermostat_target": {"entity_id": [KITCHEN, BATH]}, "phones": [ALICE, BOB]},
    )

    await _air(hass, rooms, dt_util.utcnow(), AIRING_MINUTES - 1)
    assert [phone.received for phone in phones] == [[], []]
    await _close(hass)

    await _air(hass, rooms, dt_util.utcnow() + timedelta(hours=1), AIRING_MINUTES + 5)

    for phone in phones:
        assert sorted(phone.received, key=str) == [
            (
                "Bath thermostat",
                "Bath thermostat has been aired for 20 minutes. "
                "You can close the window now.",
            ),
            (
                "Kitchen thermostat",
                "Kitchen thermostat has been aired for 20 minutes. "
                "You can close the window now.",
            ),
        ]


async def test_a_room_that_was_not_chosen_sends_nothing(hass, rooms, phones):
    """An area as the target and one phone: one message for one room."""
    (area,) = ar.async_get(hass).async_list_areas()
    await _set_up_blueprint(
        hass, BLUEPRINT, {"thermostat_target": {"area_id": area.id}, "phones": [BOB]}
    )

    await _air(hass, rooms, dt_util.utcnow(), AIRING_MINUTES)

    assert phones[0].received == []
    assert [title for title, _message in phones[1].received] == ["Kitchen thermostat"]


async def test_the_own_text_names_the_room_and_the_minutes(hass, rooms, phones):
    """The placeholders are filled in, and a later airing tells again."""
    await _set_up_blueprint(
        hass,
        BLUEPRINT,
        {
            "thermostat_target": {"entity_id": KITCHEN},
            "phones": [ALICE],
            "message": "{room}: Fenster zu, {minutes} Minuten reichen.",
        },
    )

    await _air(hass, rooms, dt_util.utcnow(), AIRING_MINUTES)
    await _close(hass)
    await _air(hass, rooms, dt_util.utcnow() + timedelta(hours=1), AIRING_MINUTES)

    assert (
        phones[0].received
        == [
            (
                "Kitchen thermostat",
                "Kitchen thermostat: Fenster zu, 20 Minuten reichen.",
            )
        ]
        * 2
    )
