"""Home Assistant accepts the airing message blueprint as the form saves it."""

from homeassistant.components.automation import config as automation_config
from homeassistant.components.blueprint.models import Blueprint, BlueprintInputs
from homeassistant.components.blueprint.schemas import BLUEPRINT_SCHEMA
from homeassistant.util.yaml import loader as yaml_loader
import pytest

from .conftest import (
    BT_ENTITY,
    make_entry,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .test_airing_blueprint import ALICE, BLUEPRINT, BOB


@pytest.mark.parametrize(
    "inputs",
    [
        {"phones": [ALICE]},
        {"phones": [ALICE, BOB]},
        {"phones": [ALICE], "message": "{room}: Fenster zu nach {minutes} Minuten."},
        {"phones": [ALICE], "message": ""},
    ],
    ids=["defaults", "two_phones", "own_text", "cleared_text"],
)
@pytest.mark.parametrize(
    "target",
    [{"entity_id": [BT_ENTITY]}, {"area_id": ["kitchen"]}, {"label_id": ["bedrooms"]}],
    ids=["thermostat", "area", "label"],
)
async def test_the_blueprint_saves(hass, fake_trv, inputs, target):
    """Thermostats, areas and labels are targets, and the text is optional."""
    set_room_sensor(hass, 19.0)
    entry = make_entry(fake_trv.profile)
    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)
    data = await hass.async_add_executor_job(yaml_loader.load_yaml, str(BLUEPRINT))
    blueprint = Blueprint(
        data, path=BLUEPRINT.name, expected_domain="automation", schema=BLUEPRINT_SCHEMA
    )
    use = {
        "use_blueprint": {
            "path": BLUEPRINT.name,
            "input": {"thermostat_target": target, **inputs},
        }
    }
    saved = BlueprintInputs(blueprint, use)
    saved.validate()

    config = await automation_config.async_validate_config_item(
        hass, "automation", saved.async_substitute()
    )

    assert config is not None
    assert config.validation_status == "ok", config.validation_error


def test_the_phones_are_the_notify_entities_of_the_mobile_app():
    """The form offers phones, several at once, and no other notify entity."""
    data = yaml_loader.load_yaml(str(BLUEPRINT))
    assert isinstance(data, dict)

    assert data["blueprint"]["input"]["phones"]["selector"] == {
        "entity": {
            "multiple": True,
            "filter": [{"integration": "mobile_app", "domain": "notify"}],
        }
    }
