"""The boost duration is a number that applies at once, to a running boost too."""

from datetime import datetime, timedelta
import math

from homeassistant.exceptions import ServiceValidationError
from homeassistant.helpers import entity_registry as er
import pytest

from .boost_room import TimeMachine, boost_room, select_preset, shown
from .conftest import BT_ENTITY, DOMAIN, counting_reloads


def _number_id(hass, entry) -> str | None:
    return er.async_get(hass).async_get_entity_id(
        "number", DOMAIN, f"{entry.entry_id}_boost_duration"
    )


async def _set(hass, entry, value: float) -> None:
    await hass.services.async_call(
        "number",
        "set_value",
        {"entity_id": _number_id(hass, entry), "value": value},
        blocking=True,
    )
    await hass.async_block_till_done()


async def test_the_number_offers_minutes_up_to_a_day(hass):
    """Its state is the stored duration, its range a day in steps of five."""
    _, _, entry = await boost_room(hass, minutes=90)

    state = hass.states.get(_number_id(hass, entry))

    assert float(state.state) == 90
    assert state.attributes["min"] == 0
    assert state.attributes["max"] == 1440
    assert state.attributes["step"] == 5
    assert state.attributes["unit_of_measurement"] == "min"
    registered = er.async_get(hass).async_get(state.entity_id)
    assert registered is not None
    assert registered.entity_category == "config"


async def test_the_number_needs_the_boost_preset(hass):
    """Without Boost there is nothing the duration could end."""
    _, _, entry = await boost_room(hass, minutes=90, presets=("eco",))

    assert _number_id(hass, entry) is None


async def test_a_new_duration_moves_the_end_of_the_running_boost(hass):
    """The change is stored, needs no reload and counts from the start."""
    bt, _, entry = await boost_room(hass, minutes=120)
    await select_preset(hass, "eco")
    time_machine = TimeMachine(hass, bt)
    await select_preset(hass, "boost")
    await time_machine.let_pass(minutes=40)

    async with counting_reloads(hass, entry) as reloads:
        await _set(hass, entry, 45)

        assert entry.options["boost_duration_minutes"] == 45
        ends_at = hass.states.get(BT_ENTITY).attributes["boost_ends_at"]
        assert datetime.fromisoformat(ends_at) == time_machine.start + timedelta(
            minutes=45
        )
        assert shown(hass)[0] == "boost"

        await _set(hass, entry, 30)
        await time_machine.let_pass(minutes=1)
        assert shown(hass)[0] == "eco"

    assert reloads == []
    assert entry.runtime_data.climate is bt


@pytest.mark.parametrize("value", [-5, 1445, math.inf])
async def test_a_duration_out_of_range_is_refused(hass, value):
    """Home Assistant refuses the call, and the duration stays."""
    bt, _, entry = await boost_room(hass, minutes=90)

    with pytest.raises(ServiceValidationError):
        await _set(hass, entry, value)

    assert bt.boost_duration_minutes == 90


async def test_a_duration_that_is_no_number_is_refused(hass):
    """``nan`` passes Home Assistant's range check, and the number refuses it."""
    bt, _, entry = await boost_room(hass, minutes=90)

    await _set(hass, entry, math.nan)

    assert bt.boost_duration_minutes == 90
    assert float(hass.states.get(_number_id(hass, entry)).state) == 90


@pytest.mark.parametrize("stored", [-30, 100000, "soon", "nan"])
async def test_an_unusable_stored_duration_is_none(hass, stored, caplog):
    """A value nobody could have set on the number leaves a boost without an end."""
    bt, _, _ = await boost_room(hass, minutes=stored)

    assert bt.boost_duration_minutes == 0
    assert "invalid boost_duration_minutes" in caplog.text
