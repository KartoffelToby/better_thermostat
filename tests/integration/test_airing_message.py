"""What the airing message says and whose name it carries."""

from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util
import pytest

from tests.unit.test_blueprints import _set_up_blueprint

from . import test_airing_blueprint as blueprint
from .test_airing_blueprint import AIRING_MINUTES, ALICE, BATH, BLUEPRINT, KITCHEN

phones = blueprint.phones
rooms = blueprint.rooms

STANDARD = "has been aired for 20 minutes. You can close the window now."


async def test_two_thermostats_of_one_area_send_different_messages(hass, rooms, phones):
    """Each message names its thermostat, whatever area both are in."""
    (area,) = ar.async_get(hass).async_list_areas()
    registered = er.async_get(hass).async_get(BATH)
    assert registered is not None
    assert registered.device_id is not None
    dr.async_get(hass).async_update_device(registered.device_id, area_id=area.id)
    await _set_up_blueprint(
        hass, BLUEPRINT, {"thermostat_target": {"area_id": area.id}, "phones": [ALICE]}
    )

    await blueprint._air(hass, rooms, dt_util.utcnow(), AIRING_MINUTES)

    assert sorted(phones[0].received, key=str) == [
        ("Bath thermostat", f"Bath thermostat {STANDARD}"),
        ("Kitchen thermostat", f"Kitchen thermostat {STANDARD}"),
    ]


@pytest.mark.parametrize(
    "text",
    ["", "  \n ", "{{ '' }}", "{{ none }}", "{% if false %}zu{% endif %}"],
    ids=["cleared", "blank", "empty_template", "none", "no_branch"],
)
async def test_an_empty_text_falls_back_to_the_standard_one(hass, rooms, phones, text):
    """A message without words helps nobody."""
    await _set_up_blueprint(
        hass,
        BLUEPRINT,
        {
            "thermostat_target": {"entity_id": KITCHEN},
            "phones": [ALICE],
            "message": text,
        },
    )

    await blueprint._air(hass, rooms, dt_util.utcnow(), AIRING_MINUTES)

    assert phones[0].received == [
        ("Kitchen thermostat", f"Kitchen thermostat {STANDARD}")
    ]
