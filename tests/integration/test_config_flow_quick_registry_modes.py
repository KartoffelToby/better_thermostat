"""Easy setup reads the modes of a TRV without a state from the entity registry.

Easy setup stores the heat/auto swap without asking. A registered TRV that
carries no state at setup still has the mode list Home Assistant keeps for it
in the entity registry, and the swap it needs follows from that list as it
does from a reported one.
"""

from homeassistant.helpers import entity_registry as er
import pytest

from custom_components.better_thermostat.config_flow import (
    ConfigFlow,
    _new_trv_draft,
    _quick_trv_facts,
)

LATE_TRV = "climate.late_trv"


async def _quick_facts_of_a_registered_trv(hass, hvac_modes: list[str] | None):
    er.async_get(hass).async_get_or_create(
        "climate",
        "generic_thermostat",
        "late_trv",
        suggested_object_id="late_trv",
        capabilities=None if hvac_modes is None else {"hvac_modes": hvac_modes},
    )
    flow = ConfigFlow()
    flow.hass = hass
    trv, _model = await _new_trv_draft(flow, LATE_TRV)
    return await _quick_trv_facts(flow, trv)


@pytest.mark.parametrize(
    ("hvac_modes", "heats_only_in_auto"),
    [
        (["off", "auto"], True),
        (["off", "heat", "auto"], False),
        (["off", "heat_cool", "auto"], False),
        (None, False),
    ],
    ids=["auto_only", "heat", "heat_cool", "no_modes_kept"],
)
async def test_a_trv_without_a_state_is_judged_by_the_modes_the_registry_keeps(
    hass, hvac_modes, heats_only_in_auto
):
    """AUTO as the only heating mode the registry lists gets the swap."""
    facts = await _quick_facts_of_a_registered_trv(hass, hvac_modes)

    assert hass.states.get(LATE_TRV) is None
    assert facts.heats_only_in_auto is heats_only_in_auto
