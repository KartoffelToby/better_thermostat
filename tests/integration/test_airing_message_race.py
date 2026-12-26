"""A window that closes in the moment its airing is finished."""

from datetime import timedelta

from freezegun import freeze_time
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er
from homeassistant.util import dt as dt_util
import pytest

from tests.unit.test_blueprints import _set_up_blueprint

from . import test_airing_blueprint as blueprint
from .conftest import WINDOW_ID, set_room_sensor
from .test_airing import observations_taken
from .test_airing_blueprint import AIRING_MINUTES, ALICE, BLUEPRINT, KITCHEN

phones = blueprint.phones
rooms = blueprint.rooms

SIX_MINUTES = (
    "Kitchen thermostat",
    "Kitchen thermostat has been aired for 6 minutes. You can close the window now.",
)


@pytest.mark.parametrize("nested", [False, True], ids=["in_a_row", "in_one_event"])
async def test_the_message_knows_the_minutes_of_a_window_just_closed(
    hass, rooms, phones, nested
):
    """The report that crosses the limit and the closing arrive back to back.

    Sensors that follow another entity report while its event is dispatched.
    Home Assistant then queues their events, and the window is closed for the
    thermostat before the automation hears that the airing was finished.
    """
    await _set_up_blueprint(
        hass,
        BLUEPRINT,
        {"thermostat_target": {"entity_id": KITCHEN}, "phones": [ALICE]},
    )

    @callback
    def report_both(_event=None) -> None:
        set_room_sensor(hass, 14.0)
        hass.states.async_set(WINDOW_ID, "off")

    hass.bus.async_listen("both_report", report_both)
    with freeze_time(dt_util.utcnow()) as frozen:
        hass.states.async_set(WINDOW_ID, "on")
        await observations_taken(hass, *rooms)
        frozen.tick(timedelta(minutes=6))
        if nested:
            hass.bus.async_fire("both_report")
        else:
            report_both()
        await observations_taken(hass, *rooms)

    assert hass.states.get(KITCHEN).attributes["airing"] == "closed"
    assert phones[0].received == [SIX_MINUTES]


async def test_the_message_needs_no_airing_sensor(hass, rooms, phones):
    """Who disables the sensor still learns how long the window was open."""
    registry = er.async_get(hass)
    registry.async_update_entity(
        "sensor.kitchen_thermostat_airing", disabled_by=er.RegistryEntryDisabler.USER
    )
    hass.states.async_remove("sensor.kitchen_thermostat_airing")
    await _set_up_blueprint(
        hass,
        BLUEPRINT,
        {"thermostat_target": {"entity_id": KITCHEN}, "phones": [ALICE]},
    )

    await blueprint._air(hass, rooms, dt_util.utcnow(), AIRING_MINUTES)

    assert [text for _title, text in phones[0].received] == [
        "Kitchen thermostat has been aired for 20 minutes. "
        "You can close the window now."
    ]


async def test_the_thermostat_publishes_when_the_airing_started(hass, rooms):
    """The start belongs to the phase and goes with it."""

    def started_at() -> str | None:
        return hass.states.get(KITCHEN).attributes["airing_started_at"]

    assert started_at() is None

    with freeze_time(dt_util.utcnow()):
        opened = dt_util.utcnow()
        hass.states.async_set(WINDOW_ID, "on")
        await observations_taken(hass, *rooms)
    assert started_at() == opened.isoformat()

    await blueprint._close(hass)
    assert started_at() is None
