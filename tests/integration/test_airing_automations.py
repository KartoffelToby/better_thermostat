"""The trigger and the condition for a finished airing.

The first half airs the room of a running thermostat, the second writes the
states of registered thermostats that are not running, as the tests of the
other triggers and conditions do.
"""

from datetime import timedelta

from homeassistant.const import STATE_UNAVAILABLE, STATE_UNKNOWN
from homeassistant.helpers import (
    area_registry as ar,
    device_registry as dr,
    entity_registry as er,
)
from homeassistant.util import dt as dt_util
import pytest
from pytest_homeassistant.common import async_fire_time_changed

from . import test_airing as airing, test_purpose_specific_automations as automations
from .conftest import BT_ENTITY, WINDOW_ID
from .test_purpose_specific_automations import FIRST, FOREIGN, SECOND

area = automations.area

TRIGGER = "airing_finished"
CONDITION = "is_airing_finished"


async def _phase(hass, entity_id: str, phase: str | None) -> None:
    """Publish a thermostat in this phase, None for one without a window sensor."""
    await automations._publish(
        hass, entity_id, airing=Ellipsis if phase is None else phase
    )


# --- A running thermostat ---------------------------------------------------


async def test_a_finished_airing_triggers_once_for_its_area(hass):
    """The area's automation runs with the airing's end and not again."""
    room = await airing._room(hass, outdoor=0.0)
    kitchen = ar.async_get(hass).async_create("Kitchen").id
    registered = er.async_get(hass).async_get(BT_ENTITY)
    assert registered is not None
    assert registered.device_id is not None
    dr.async_get(hass).async_update_device(registered.device_id, area_id=kitchen)
    calls = await automations._arm(hass, TRIGGER, {"area_id": kitchen})

    await room.contact(WINDOW_ID, "on")
    await room.let_pass(9)
    assert calls == []

    await room.let_pass(5)
    assert room.phase == "finished"
    assert [call.data["entity_id"] for call in calls] == [BT_ENTITY]

    await room.contact(WINDOW_ID, "off")
    assert room.phase == "closed"
    assert len(calls) == 1

    await room.contact(WINDOW_ID, "on")
    await room.let_pass(10)
    assert len(calls) == 2


async def test_the_condition_holds_while_the_airing_is_finished(hass):
    """The condition passes from the airing's end until the window closes."""
    room = await airing._room(hass, outdoor=0.0)
    passes = await automations._checker(hass, CONDITION, {"entity_id": BT_ENTITY})
    assert not await passes()

    await room.contact(WINDOW_ID, "on")
    assert not await passes()
    await room.let_pass(10)
    assert await passes()

    await room.contact(WINDOW_ID, "off")
    assert not await passes()


# --- Transitions ------------------------------------------------------------


@pytest.mark.parametrize("before", ["closed", "finished", STATE_UNKNOWN, None])
async def test_only_a_running_airing_can_finish(hass, area, before):
    """The trigger watches for the end of an airing and for nothing else."""
    await _phase(hass, FIRST, before)
    calls = await automations._arm(hass, TRIGGER, area)

    await _phase(hass, FIRST, "finished")

    assert calls == []


async def test_a_thermostat_that_comes_back_finished_does_not_trigger(hass, area):
    """The airing it was in ended while nobody saw it."""
    await _phase(hass, FIRST, "airing")
    calls = await automations._arm(hass, TRIGGER, area)
    hass.states.async_set(FIRST, STATE_UNAVAILABLE, {})
    await hass.async_block_till_done()

    await _phase(hass, FIRST, "finished")

    assert calls == []


async def test_a_foreign_climate_entity_does_not_trigger(hass, area):
    """Another integration's attribute of this name is none of ours."""
    await _phase(hass, FOREIGN, "airing")
    calls = await automations._arm(hass, TRIGGER, area)

    await _phase(hass, FOREIGN, "finished")

    assert calls == []


# --- Behaviour and duration -------------------------------------------------


@pytest.mark.parametrize(("behavior", "fired"), [("each", 2), ("first", 1), ("all", 1)])
async def test_the_behavior_decides_which_room_triggers(hass, area, behavior, fired):
    """Each room, the first of the area or the last of it."""
    for entity_id in (FIRST, SECOND):
        await _phase(hass, entity_id, "airing")
    calls = await automations._arm(hass, TRIGGER, area, behavior=behavior)

    await _phase(hass, FIRST, "finished")
    assert len(calls) == (0 if behavior == "all" else 1)
    await _phase(hass, SECOND, "finished")

    assert len(calls) == fired


async def test_the_trigger_waits_out_its_duration(hass, area):
    """A window closed before the duration is over keeps the automation quiet."""
    await _phase(hass, FIRST, "airing")
    calls = await automations._arm(
        hass, TRIGGER, {"entity_id": FIRST}, **{"for": {"minutes": 5}}
    )

    await _phase(hass, FIRST, "finished")
    await _phase(hass, FIRST, "closed")
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert calls == []

    await _phase(hass, FIRST, "airing")
    await _phase(hass, FIRST, "finished")
    assert calls == []
    async_fire_time_changed(hass, dt_util.utcnow() + timedelta(minutes=6))
    await hass.async_block_till_done()
    assert len(calls) == 1


async def test_the_condition_counts_its_duration_from_the_end_of_the_airing(
    hass, area, freezer
):
    """How long the window was open before does not count."""
    await _phase(hass, FIRST, "airing")
    freezer.tick(timedelta(hours=1))
    await _phase(hass, FIRST, "finished")
    passes = await automations._checker(
        hass, CONDITION, {"entity_id": FIRST}, **{"for": {"minutes": 5}}
    )
    assert not await passes()

    freezer.tick(timedelta(minutes=6))
    assert await passes()


# --- Thermostats without a window sensor ------------------------------------


async def test_a_room_without_a_window_sensor_does_not_hold_up_all(hass, area):
    """Such a room has no airing that could finish."""
    await _phase(hass, FIRST, "airing")
    await _phase(hass, SECOND, None)
    calls = await automations._arm(hass, TRIGGER, area, behavior="all")

    await _phase(hass, FIRST, "finished")

    assert len(calls) == 1


async def test_the_condition_leaves_out_a_room_without_a_window_sensor(hass, area):
    """With ``all``, only rooms that can be aired have to be finished."""
    await _phase(hass, FIRST, "airing")
    await _phase(hass, SECOND, None)
    passes = await automations._checker(hass, CONDITION, area, behavior="all")
    assert not await passes()

    await _phase(hass, FIRST, "finished")
    assert await passes()

    await _phase(hass, SECOND, "airing")
    assert not await passes()
