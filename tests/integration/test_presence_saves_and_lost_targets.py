"""A quiet room writes nothing to the disk, and a lost target is no Away."""

from unittest.mock import patch

from homeassistant.components.climate import HVACMode
from homeassistant.core import State
import pytest
from pytest_homeassistant.common import mock_restore_cache_with_extra_data

from .conftest import (
    BT_ENTITY,
    build_devices,
    set_room_sensor,
    setup_entry,
    wait_for_startup,
)
from .device_profiles import GENERIC_HEAT_TRV
from .presence_room import ANNA, MOTION, presence_entry, presence_room


@pytest.mark.parametrize("motion", ["on", "off"])
async def test_a_room_in_which_nothing_changes_is_not_saved(hass, motion):
    room = await presence_room(hass, sensors=(MOTION,))
    await room.report(MOTION, motion)
    await room.let_pass(minutes=60)

    with patch.object(room.bt, "schedule_save_state") as save:
        await room.let_pass(minutes=5)

    from_presence = [
        call for call in save.call_args_list if not call.args and not call.kwargs
    ]
    assert len(from_presence) == 0


async def test_a_return_without_a_saved_target_takes_the_last_manual_one(hass):
    """The own target of the user is lost, the one they set last is not."""
    saved = State(
        BT_ENTITY,
        HVACMode.HEAT,
        {
            "temperature": 16.0,
            "preset_mode": "away",
            "current_temperature": 18.0,
            "preset_heat_temperatures": '{"none": 21.5}',
        },
    )
    extra = {"absence": {"phase": "away", "return_preset": "none"}}
    mock_restore_cache_with_extra_data(hass, ((saved, extra),))
    await build_devices(hass, GENERIC_HEAT_TRV)
    set_room_sensor(hass, 18.0)
    hass.states.async_set(ANNA, "home")
    entry = presence_entry()

    await setup_entry(hass, entry)
    await wait_for_startup(hass, entry)

    attributes = hass.states.get(BT_ENTITY).attributes
    assert (attributes["preset_mode"], attributes["temperature"]) == ("none", 21.5)
